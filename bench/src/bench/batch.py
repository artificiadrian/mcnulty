"""Plans a batch, previews it, runs its attempts one after another, and continues a stopped one."""

import datetime
import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from itertools import product
from pathlib import Path

from bench.archive import ArchiveError, iter_unpacked, log_bytes, pack_attempt
from bench.attempts import Cancelled, Errored, Graded, Planned, Result, Unfinished, read_summary
from bench.checkouts import changes, checkout_revision
from bench.conditions import settings_changes
from bench.execution.resources import ModelSource, Setup, build_images, kept_images, release_harness, sweep
from bench.execution.runner import run_task
from bench.locks import BusyError, batch_lock, exclusive
from bench.results import (
    CANCELLED_EXIT,
    Batch,
    attempt_folder,
    batch_name,
    describe_scores,
    plan_attempt,
    read_settings,
    recover,
    save_summary,
    write_json,
)
from bench.revisions import CodeRevisions
from bench.suites.base import Status
from bench.suites.suite import Checkout, Task

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Plan:
    """Store one round, so previewing a large repeat count stays cheap."""

    tasks: tuple[Task, ...]
    repeat: int

    def __iter__(self):
        return product(range(1, self.repeat + 1), self.tasks)

    @property
    def attempts(self):
        return len(self.tasks) * self.repeat


def preview(tasks: list[Task], batch: Batch, against: Path | None):
    plan = Plan(tuple(tasks), batch.repeat)
    changes: list[str] = []
    if against is not None:
        # The saved summary already contains the entire plan. Recovery would create a lock file.
        try:
            rows = read_summary((against / "summary.json").read_bytes())
        except OSError, ValueError:
            message = f"unreadable or invalid summary.json in {against}"
            raise ValueError(message) from None
        changes.append(f"Baseline attempts  {len(rows)}")
        old = {row.planned.task for row in rows}
        new = {task.id for task in plan.tasks}
        changes.extend(f"Added {task}" for task in sorted(new - old))
        changes.extend(f"Removed {task}" for task in sorted(old - new))
        changes.extend(settings_changes(read_settings(against), batch))

    count = plan.attempts
    print(f"Attempts  {count}   Tasks  {len(plan.tasks)}   Rounds  {plan.repeat}")
    for suite, total in Counter(task.suite.name for task in plan.tasks).items():
        print(f"Attempts in {suite}  {total * plan.repeat}")
    dollars, cents = divmod(count * batch.cents, 100)
    print(f"Combined soft limit ${dollars}.{cents:02} (in-flight calls can exceed it)")
    print(f"Combined harness timeouts {count * batch.timeout:g}s")
    for line in changes:
        print(line if line.isprintable() else ascii(line))
    print("Order per round")
    for task in plan.tasks:
        print(f"  {task.id}")


def run(tasks: list[Task], batch: Batch, setup: Setup, runs: Path):
    """Run a new batch in its own folder below `runs`."""
    run_dir = runs / batch_name(datetime.datetime.now(datetime.UTC))
    run_dir.mkdir(parents=True)
    print(f"logs in {run_dir}", flush=True)
    write_json(run_dir / "batch.json", asdict(batch))
    with exclusive(batch_lock(run_dir), wait=True):
        return run_batch(run_dir, tasks, batch, setup)


def run_batch(run_dir: Path, tasks: list[Task], batch: Batch, setup: Setup):
    attempts = Plan(tuple(tasks), batch.repeat)
    results: list[Result] = [
        Unfinished(plan_attempt(task, attempt, image=setup.images.harness)) for attempt, task in attempts
    ]
    return run_unfinished(run_dir, results, tasks, batch, setup)


def run_unfinished(run_dir: Path, results: list[Result], tasks: Iterable[Task], batch: Batch, setup: Setup):
    """Run every attempt that has no result yet, in plan order."""
    sweep()
    with kept_images(setup.images, run_dir.name):
        code = run_in_order(run_dir, results, tasks, batch, setup)
    if not any(unfinished(row) for row in results):
        release_harness(run_dir.name)
    return code


def run_in_order(run_dir: Path, results: list[Result], tasks: Iterable[Task], batch: Batch, setup: Setup):
    """Replaces each unfinished row of `results` as its attempt ends."""
    save_summary(run_dir, results)
    by_id = {task.id: task for task in tasks}
    for index, row in enumerate(results):
        if not isinstance(row, Unfinished):
            continue
        planned = row.planned
        folder = run_dir / planned.id
        result = run_task(by_id[planned.task], setup, batch=batch, run_dir=folder, attempt=planned.attempt)
        evidence = result.evidence
        results[index] = result
        save_summary(run_dir, results)
        print(f"{result.status:9} {evidence.seconds:7.0f}s  {planned.task}  {evidence.summary[:120]}")
        try:
            pack_attempt(folder)
        except (ArchiveError, OSError) as error:
            logger.warning("%s: logs stay uncompressed: %s", planned.id, error)
        if isinstance(result, Cancelled):
            return CANCELLED_EXIT
    print(*describe_scores(results), sep="\n")
    return int(any(result.status not in (Status.PASS, Status.UNGRADED) for result in results))


def unready_checkout(tasks: Iterable[Task]):
    """Why the tasks cannot run, or nothing. Runs share the checkouts' files, so none may repair them."""
    chosen = list(tasks)
    for suite in {task.suite.name: task.suite for task in chosen}.values():
        folders = {task.folder: task.root for task in chosen if task.suite.name == suite.name}
        if isinstance(suite.source, Checkout):
            [root] = set(folders.values())
            if changes(root, folders, suite.source.fixes, untracked=False):
                return f"the {suite.name} checkout is not ready. Run `bench fetch {suite.name}`"
    return ""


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
    salt: str,
    code: CodeRevisions,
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
    with exclusive(batch_lock(run_dir), wait=False):
        batch = read_settings(run_dir)
        if batch is None:
            message = f"unreadable or missing batch.json in {run_dir}"
            raise ContinueError(message)
        try:
            rows = read_summary((run_dir / "summary.json").read_bytes())
        except OSError, ValueError:
            message = f"unreadable or invalid summary.json in {run_dir}"
            raise ContinueError(message) from None
        rows = [recover(run_dir, row) for row in rows]
        if unknown := sorted(named - {row.planned.id for row in rows}):
            message = f"no such attempt in the batch: {', '.join(unknown)}"
            raise ContinueError(message)
        again = [row for row in rows if unfinished(row) or row.planned.id in named]
        if not again:
            print("Nothing to continue.")
            return 0
        tasks = {task.id: task for task in inventory}
        check_unchanged(batch, again, tasks)
        setup = Setup(images=build_images(harness_image(rows)), models=models, salt=salt)
        print(f"continuing {run_dir}")
        print(f"Kept attempts  {len(rows) - len(again)}   Attempts to run  {len(again)}")
        print(f"Combined soft limit ${len(again) * batch.cents / 100:.2f}", flush=True)
        for row in again:
            print(f"  {row.planned.id}  was {row.status}")
        write_json(run_dir / "batch.json", asdict(with_code(batch, code)))
        for row in again:
            set_aside(run_dir, row.planned)
        results = [
            Unfinished(plan_attempt(tasks[row.planned.task], row.planned.attempt, image=setup.images.harness))
            if row in again
            else row
            for row in rows
        ]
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
    if problem := unready_checkout(tasks[row.planned.task] for row in again):
        raise ContinueError(problem)


def harness_image(rows: list[Result]):
    """The exact build the batch started with. Its tag may have moved since."""
    images = {row.planned.image for row in rows}
    image = images.pop()
    if images or image is None:
        message = "the batch does not record one harness image"
        raise ContinueError(message)
    return image


def with_code(batch: Batch, code: CodeRevisions):
    """The settings to save, without a revision that no longer describes every attempt."""
    runner, pricing = batch.runner_revision, batch.pricing_revision
    if runner != code.runner:
        print("Bench's code changed since this batch started, so its attempts ran on different versions.")
        runner = None
    if pricing != code.pricing:
        print("The models or prices changed since this batch started.")
        pricing = None
    return replace(batch, runner_revision=runner, pricing_revision=pricing)


def pack_batch(run_dir: Path):
    """Pack the logs of a stopped batch. Return their size before and after, and what went wrong."""
    before = after = 0
    problems: list[str] = []
    try:
        with exclusive(batch_lock(run_dir), wait=False):
            for folder in iter_unpacked(run_dir):
                before += log_bytes(folder)
                try:
                    pack_attempt(folder)
                except (ArchiveError, OSError) as error:
                    problems.append(f"{folder.relative_to(run_dir)}: {error}")
                after += log_bytes(folder)
    except BusyError:
        problems.append("still running")
    return before, after, problems


def set_aside(run_dir: Path, planned: Planned):
    """Keep what a repeated attempt left, out of the way of its next run."""
    folder = attempt_folder(run_dir, planned)
    if not folder.exists():
        return
    kept = run_dir / "replaced" / planned.id
    kept.mkdir(parents=True, exist_ok=True)
    _ = folder.rename(kept / str(len(list(kept.iterdir())) + 1))
