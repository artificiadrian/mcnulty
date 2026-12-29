"""Plans a batch, previews it, runs its attempts one after another, and continues a stopped one."""

import datetime
import logging
from collections.abc import Iterable, Iterator
from dataclasses import replace
from itertools import product
from pathlib import Path

from bench.analysis.conditions import price_changes, settings_changes
from bench.analysis.text import counted, describe_limits
from bench.analysis.timelines import save_facts
from bench.checkouts import checkout_revision, ready_checkouts
from bench.contract import CANCELLED_EXIT
from bench.docker import check_engine
from bench.execution.cleanup import sweep
from bench.execution.images import batch_images, release_harness
from bench.execution.model_proxy import ModelSource
from bench.execution.runner import Setup, run_task
from bench.locks import batch_lock, claim, exclusive
from bench.records import Record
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
from bench.terminal.progress import (
    AttemptEnded,
    AttemptStarted,
    BatchEnded,
    BatchStarted,
    Remark,
    Show,
    Working,
)
from bench.verdicts import Status

logger = logging.getLogger(__name__)


class Changes(Record):
    """What differs from the plan of a saved batch."""

    folder: Path
    attempts: int
    """How many the saved batch planned."""
    added: tuple[str, ...]
    removed: tuple[str, ...]
    settings: tuple[str, ...]


class Plan(Record):
    """What `bench run` would do, as `bench preview --json` prints it."""

    name: str
    image: str
    attempts: int
    rounds: int
    tasks: tuple[str, ...]
    """In the order of each round."""
    limit_usd: float
    limit_seconds: float
    not_downloaded: tuple[str, ...]
    """The suites that the patterns name and that still need a fetch."""
    unmatched: tuple[str, ...]
    """The patterns that select nothing."""
    against: Changes | None


def changes(tasks: list[Task], batch: Batch, against: Path):
    # The saved summary already contains the entire plan. Recovery would create a lock file.
    try:
        rows = read_summary((against / "summary.json").read_bytes())
    except (OSError, ValueError) as error:
        message = f"unreadable or invalid summary.json in {against}: {cause(error)}"
        raise ValueError(message) from None
    old = {row.planned.task for row in rows}
    new = {task.id for task in tasks}
    return Changes(
        folder=against,
        attempts=len(rows),
        added=tuple(sorted(new - old)),
        removed=tuple(sorted(old - new)),
        settings=tuple(settings_changes(read_settings(against), batch)),
    )


def preview(
    tasks: list[Task],
    batch: Batch,
    against: Path | None,
    not_downloaded: tuple[str, ...] = (),
    unmatched: tuple[str, ...] = (),
):
    count = len(tasks) * batch.repeat
    return Plan(
        name=batch.name,
        image=batch.image,
        attempts=count,
        rounds=batch.repeat,
        tasks=tuple(task.id for task in tasks),
        limit_usd=count * batch.cents / 100,
        limit_seconds=count * batch.timeout,
        not_downloaded=not_downloaded,
        unmatched=unmatched,
        against=changes(tasks, batch, against) if against else None,
    )


def order_heading(plan: Plan):
    return "Order of each round" if plan.rounds > 1 else "Order"


def describe_plan(plan: Plan, batch: Batch) -> Iterator[str]:
    yield plan.name or plan.image
    yield describe_limits(len(plan.tasks), plan.rounds, batch.cents, batch.timeout)
    yield "One model call per attempt can pass the spending limit. The time is the harness's alone."
    if found := plan.against:
        yield ""
        yield f"Compared with {found.folder}, which planned {counted(found.attempts, 'attempt')}"
        yield from (f"Added {task}" for task in found.added)
        yield from (f"Removed {task}" for task in found.removed)
        yield from found.settings
    yield ""
    yield order_heading(plan)
    yield from (f"  {task}" for task in plan.tasks)


def run(tasks: list[Task], batch: Batch, models: ModelSource, runs: Path, code: Code, show: Show):
    """Run a new batch in its own folder below `runs`."""
    run_dir = runs / batch_name(datetime.datetime.now(datetime.UTC))
    with exclusive(batch_lock(run_dir), wait=True):
        check_engine()
        planned = [plan_attempt(task, n) for n, task in product(range(1, batch.repeat + 1), tasks)]
        show(BatchStarted(run_dir, batch, tuple(planned)))
        show(Working("setup", "removing what killed runs left"))
        sweep()
        show(Working("setup", "building Bench's own images"))
        with batch_images(batch.image, run_dir.name) as images:
            run_dir.mkdir(parents=True)
            save_patch(run_dir, code)
            save_settings(run_dir, batch)
            return run_batch(run_dir, tasks, batch, Setup(images=images, models=models, show=show))


def run_batch(run_dir: Path, tasks: list[Task], batch: Batch, setup: Setup):
    results = [
        Unfinished(plan_attempt(task, attempt, image=setup.images.harness))
        for attempt, task in product(range(1, batch.repeat + 1), tasks)
    ]
    save_summary(run_dir, results)
    return run_unfinished(run_dir, results, tasks, batch, setup)


def run_unfinished(run_dir: Path, rows: Iterable[Result], tasks: Iterable[Task], batch: Batch, setup: Setup):
    """Run every attempt that has no result yet, in plan order, and save the summary after each."""
    results, show = list(rows), setup.show
    by_id = {task.id: task for task in tasks}
    try:
        for index, row in enumerate(results):
            if not isinstance(row, Unfinished):
                continue
            planned = row.planned
            folder = run_dir / planned.id
            show(AttemptStarted(planned))
            result = run_task(by_id[planned.task], planned, setup, batch=batch, run_dir=folder)
            results[index] = result
            save_summary(run_dir, results)
            try:
                pack_attempt(folder)
            except (ArchiveError, OSError) as error:
                logger.warning("%s: logs stay uncompressed: %s", planned.id, error)
            save_facts(folder)
            show(AttemptEnded(result))
            if isinstance(result, Cancelled):
                return CANCELLED_EXIT
    finally:
        left = sum(unfinished(row) for row in results)
        if not left:
            release_harness(run_dir.name)
        show(BatchEnded(tuple(results), left))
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
    show: Show,
    named: Iterable[str] = (),
):
    """Finish a stopped batch in its own folder, with its saved settings and harness image.

    `named` attempts, such as `argus/APEX-001-25/2`, run again whatever their result.
    """
    named = frozenset(named)
    run_dir = run_dir.resolve()
    if not run_dir.is_dir():
        message = f"no batch in {run_dir}. Name a folder that `bench run` printed"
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
            show(Remark("Nothing to continue. Every attempt has an outcome."))
            return 0
        tasks = {task.id: task for task in inventory}
        check_unchanged(batch, again, tasks)
        image = harness_image(rows)
        check_engine()
        show(BatchStarted(run_dir, batch, tuple(row.planned for row in again), len(rows) - len(again)))
        versioned = with_version(batch, code.version, show)
        show(Working("setup", "removing what killed runs left"))
        sweep()
        show(Working("setup", "building Bench's own images"))
        with (
            ready_checkouts(tasks[row.planned.task] for row in again),
            batch_images(image, run_dir.name) as images,
        ):
            if versioned is not batch:
                save_patch(run_dir, code)
                save_settings(run_dir, versioned)
            results = [Unfinished(row.planned) if row in again else row for row in rows]
            # A result still in its folder is found again if Bench is killed between these two steps.
            save_summary(run_dir, results)
            for row in again:
                set_aside(run_dir, row.planned)
            setup = Setup(images=images, models=models, show=show)
            return run_unfinished(run_dir, results, tasks.values(), batch, setup)


def check_unchanged(batch: Batch, again: list[Result], tasks: dict[str, Task]):
    if missing := sorted({row.planned.task for row in again} - tasks.keys()):
        message = f"tasks no longer available: {', '.join(missing)}"
        raise ContinueError(message)
    checkouts = {task.suite.name: task.root for task in (tasks[row.planned.task] for row in again)}
    for revision in batch.revisions:
        root = checkouts.get(revision.suite)
        if root and checkout_revision(root) != revision.commit:
            message = f"the {revision.suite} checkout is not at the batch's commit {revision.commit}. "
            message += f"With the Bench version of the batch, run: uv run bench fetch {revision.suite}"
            raise ContinueError(message)


def harness_image(rows: list[Result]):
    """The exact build the batch started with. Its tag may have moved since."""
    images = {row.planned.image for row in rows}
    image = images.pop()
    if images or image is None:
        message = "the batch does not record one harness image"
        raise ContinueError(message)
    return image


def with_version(batch: Batch, version: Version, show: Show):
    """Adds other code or prices, so the batch shows all its attempts ran on. Returns `batch` itself when
    there is nothing to add."""
    if not batch.versions:
        show(Remark("This batch did not record the code and prices it started with."))
        return batch
    last = batch.versions[-1]
    if (last.digest, last.prices) == (version.digest, version.prices):
        return batch
    show(Remark("Bench's code changed since this batch started, so its attempts ran on different versions."))
    for line in price_changes(last.prices, version.prices):
        show(Remark(line))
    return replace(batch, versions=(*batch.versions, version))


def set_aside(run_dir: Path, planned: Planned):
    """Keep what a repeated attempt left, out of the way of its next run."""
    folder = attempt_folder(run_dir, planned)
    if not folder.exists():
        return
    kept = run_dir / "replaced" / planned.id
    kept.mkdir(parents=True, exist_ok=True)
    _ = folder.rename(kept / str(len(list(kept.iterdir())) + 1))
