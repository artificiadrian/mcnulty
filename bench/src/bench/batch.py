"""Plans a batch, previews it, runs its attempts one after another, and continues a stopped one."""

import datetime
import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from itertools import product
from pathlib import Path

from bench.analysis.conditions import price_changes, settings_changes
from bench.analysis.text import describe_scores
from bench.analysis.timelines import save_facts
from bench.checkouts import checkout_revision, ready_checkouts
from bench.contract import CANCELLED_EXIT
from bench.docker import check_engine
from bench.execution.cleanup import sweep
from bench.execution.images import batch_images, release_harness
from bench.execution.model_proxy import ModelSource
from bench.execution.runner import Setup, run_task
from bench.locks import batch_lock, claim, exclusive
from bench.revisions import Code, save_patch
from bench.saved.archive import ArchiveError, pack_attempt
from bench.saved.attempts import (
    Cancelled,
    Errored,
    Graded,
    Planned,
    Result,
    Unfinished,
    cause,
    read_summary,
)
from bench.saved.batches import (
    Batch,
    Version,
    attempt_folder,
    batch_name,
    plan_attempt,
    read_settings,
    recover,
    save_settings,
    save_summary,
)
from bench.suites.suite import Task
from bench.verdicts import Status

logger = logging.getLogger(__name__)


def preview(tasks: list[Task], batch: Batch, against: Path | None):
    changes: list[str] = []
    if against is not None:
        # The saved summary already contains the entire plan. Recovery would create a lock file.
        try:
            rows = read_summary((against / "summary.json").read_bytes())
        except (OSError, ValueError) as error:
            message = f"unreadable or invalid summary.json in {against}: {cause(error)}"
            raise ValueError(message) from None
        changes.append(f"Baseline attempts  {len(rows)}")
        old = {row.planned.task for row in rows}
        new = {task.id for task in tasks}
        changes.extend(f"Added {task}" for task in sorted(new - old))
        changes.extend(f"Removed {task}" for task in sorted(old - new))
        changes.extend(settings_changes(read_settings(against), batch))

    count = len(tasks) * batch.repeat
    print(f"Attempts  {count}   Tasks  {len(tasks)}   Rounds  {batch.repeat}")
    for suite, total in Counter(task.suite.name for task in tasks).items():
        print(f"Attempts in {suite}  {total * batch.repeat}")
    dollars, cents = divmod(count * batch.cents, 100)
    print(f"Combined spending limit ${dollars}.{cents:02} (one call per attempt can pass it)")
    print(f"Combined harness timeouts {count * batch.timeout:g}s")
    for line in changes:
        print(line if line.isprintable() else ascii(line))
    print("Order per round")
    for task in tasks:
        print(f"  {task.id}")


def run(tasks: list[Task], batch: Batch, models: ModelSource, runs: Path, code: Code):
    """Run a new batch in its own folder below `runs`."""
    run_dir = runs / batch_name(datetime.datetime.now(datetime.UTC))
    with exclusive(batch_lock(run_dir), wait=True):
        check_engine()
        sweep()
        with batch_images(batch.image, run_dir.name) as images:
            run_dir.mkdir(parents=True)
            print(f"logs in {run_dir}", flush=True)
            save_patch(run_dir, code)
            save_settings(run_dir, batch)
            return run_batch(run_dir, tasks, batch, Setup(images=images, models=models))


def run_batch(run_dir: Path, tasks: list[Task], batch: Batch, setup: Setup):
    results = [
        Unfinished(plan_attempt(task, attempt, image=setup.images.harness))
        for attempt, task in product(range(1, batch.repeat + 1), tasks)
    ]
    save_summary(run_dir, results)
    return run_unfinished(run_dir, results, tasks, batch, setup)


def run_unfinished(run_dir: Path, rows: Iterable[Result], tasks: Iterable[Task], batch: Batch, setup: Setup):
    """Run every attempt that has no result yet, in plan order, and save the summary after each."""
    results = list(rows)
    by_id = {task.id: task for task in tasks}
    try:
        for index, row in enumerate(results):
            if not isinstance(row, Unfinished):
                continue
            planned = row.planned
            folder = run_dir / planned.id
            result = run_task(by_id[planned.task], planned, setup, batch=batch, run_dir=folder)
            results[index] = result
            save_summary(run_dir, results)
            try:
                pack_attempt(folder)
            except (ArchiveError, OSError) as error:
                logger.warning("%s: logs stay uncompressed: %s", planned.id, error)
            save_facts(folder)
            evidence = result.evidence
            print(f"{result.status:9} {evidence.seconds:7.0f}s  {planned.task}  {evidence.summary[:120]}")
            if isinstance(result, Cancelled):
                return CANCELLED_EXIT
    finally:
        if not any(unfinished(row) for row in results):
            release_harness(run_dir.name)
    print(*describe_scores(results), sep="\n")
    return int(any(result.status is not Status.PASS for result in results))


class ContinueError(Exception):
    """The batch cannot be continued. Raised before any of its files change."""


def unfinished(row: Result):
    """Whether an attempt has no outcome of the agent: it was cancelled, never ran, or its harness never ran
    to an end. An error with an exit code or a timeout belongs to the agent and counts as finished."""
    match row:
        case Unfinished() | Cancelled():
            return True
        case Errored(ending=ending):
            return ending is None
        case Graded():
            return False


def continue_batch(
    run_dir: Path,
    inventory: list[Task],
    models: ModelSource,
    code: Code,
    named: Iterable[str] = (),
):
    """Finish a stopped batch in its own folder, with its saved settings and harness image.

    `named` attempts, such as `argus/APEX-001-25/2`, run again whatever their result.
    """
    named = frozenset(named)
    run_dir = run_dir.resolve()
    if not run_dir.is_dir():
        message = f"no batch in {run_dir}"
        raise ContinueError(message)
    with claim(batch_lock(run_dir)):
        batch = read_settings(run_dir)
        if batch is None:
            message = f"unreadable or missing batch.json in {run_dir}"
            raise ContinueError(message)
        try:
            rows = read_summary((run_dir / "summary.json").read_bytes())
        except (OSError, ValueError) as error:
            message = f"unreadable or invalid summary.json in {run_dir}: {cause(error)}"
            raise ContinueError(message) from None
        rows = [recover(run_dir, row) for row in rows]
        if unknown := sorted(named - {row.planned.id for row in rows}):
            message = f"no such attempt in the batch: {', '.join(unknown)}"
            raise ContinueError(message)
        again = [row for row in rows if unfinished(row) or row.planned.id in named]
        if not again:
            # A batch that was killed at its very end still has its image.
            release_harness(run_dir.name)
            print("Nothing to continue.")
            return 0
        tasks = {task.id: task for task in inventory}
        check_unchanged(batch, again, tasks)
        image = harness_image(rows)
        check_engine()
        sweep()
        with (
            ready_checkouts(tasks[row.planned.task] for row in again),
            batch_images(image, run_dir.name) as images,
        ):
            print(f"continuing {run_dir}")
            print(f"Kept attempts  {len(rows) - len(again)}   Attempts to run  {len(again)}")
            print(f"Combined spending limit ${len(again) * batch.cents / 100:.2f}", flush=True)
            for row in again:
                print(f"  {row.planned.id}  was {row.status}")
            versioned = with_version(batch, code.version)
            if versioned is not batch:
                save_patch(run_dir, code)
                save_settings(run_dir, versioned)
            results = [Unfinished(row.planned) if row in again else row for row in rows]
            # A result still in its folder is found again if Bench is killed between these two steps.
            save_summary(run_dir, results)
            for row in again:
                set_aside(run_dir, row.planned)
            setup = Setup(images=images, models=models)
            return run_unfinished(run_dir, results, tasks.values(), batch, setup)


def check_unchanged(batch: Batch, again: list[Result], tasks: dict[str, Task]):
    if missing := sorted({row.planned.task for row in again} - tasks.keys()):
        message = f"tasks no longer available: {', '.join(missing)}"
        raise ContinueError(message)
    checkouts = {task.suite.name: task.root for task in (tasks[row.planned.task] for row in again)}
    for revision in batch.revisions:
        root = checkouts.get(revision.suite)
        if root and checkout_revision(root) != revision.commit:
            message = f"the {revision.suite} checkout is not at the batch's commit {revision.commit}"
            raise ContinueError(message)


def harness_image(rows: list[Result]):
    """The exact build the batch started with. Its tag may have moved since."""
    images = {row.planned.image for row in rows}
    image = images.pop()
    if images or image is None:
        message = "the batch does not record one harness image"
        raise ContinueError(message)
    return image


def with_version(batch: Batch, version: Version):
    """Adds other code or prices, so the batch shows all its attempts ran on. Returns `batch` itself when
    there is nothing to add."""
    if not batch.versions:
        print("This batch did not record the code and prices it started with.")
        return batch
    last = batch.versions[-1]
    if (last.digest, last.prices) == (version.digest, version.prices):
        return batch
    print("Bench's code changed since this batch started, so its attempts ran on different versions.")
    for line in price_changes(last.prices, version.prices):
        print(line)
    return replace(batch, versions=(*batch.versions, version))


def set_aside(run_dir: Path, planned: Planned):
    """Keep what a repeated attempt left, out of the way of its next run."""
    folder = attempt_folder(run_dir, planned)
    if not folder.exists():
        return
    kept = run_dir / "replaced" / planned.id
    kept.mkdir(parents=True, exist_ok=True)
    _ = folder.rename(kept / str(len(list(kept.iterdir())) + 1))
