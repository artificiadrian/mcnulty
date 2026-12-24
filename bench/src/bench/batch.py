"""Plans a batch, previews it, runs its attempts one after another, and continues a stopped one."""

import datetime
import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from itertools import product
from pathlib import Path

from mcnulty.providers.base import Provider

from bench import paths
from bench.archive import ArchiveError, iter_unpacked, log_bytes, pack_attempt
from bench.checkouts import checkout_revision
from bench.dashboard.report import read_settings, settings_changes
from bench.execution.resources import Images, build_images, read_salt
from bench.execution.runner import run_task
from bench.locks import BusyError, batch_lock, exclusive
from bench.results import (
    CANCELLED_EXIT,
    SUMMARY,
    Batch,
    Result,
    attempt_folder,
    batch_name,
    describe_scores,
    incomplete,
    recover,
    save_summary,
    write_json,
)
from bench.revisions import pricing_revision, runner_revision
from bench.suites.base import Status, Task
from bench.suites.registry import SUITES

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
            rows = SUMMARY.validate_json((against / "summary.json").read_bytes())
        except OSError, ValueError:
            message = f"unreadable or invalid summary.json in {against}"
            raise ValueError(message) from None
        changes.append(f"Baseline attempts  {len(rows)}")
        old = {row.task for row in rows}
        new = {task.id for task in plan.tasks}
        changes.extend(f"Added {task}" for task in sorted(new - old))
        changes.extend(f"Removed {task}" for task in sorted(old - new))
        changes.extend(settings_changes(read_settings(against), batch))

    count = plan.attempts
    print(f"Attempts  {count}   Tasks  {len(plan.tasks)}   Rounds  {plan.repeat}")
    for suite, total in Counter(task.suite for task in plan.tasks).items():
        print(f"Attempts in {suite}  {total * plan.repeat}")
    dollars, cents = divmod(count * batch.cents, 100)
    print(f"Combined soft limit ${dollars}.{cents:02} (in-flight calls can exceed it)")
    print(f"Combined harness timeouts {count * batch.timeout:g}s")
    for line in changes:
        print(line if line.isprintable() else ascii(line))
    print("Order per round")
    for task in plan.tasks:
        print(f"  {task.id}")


def run(tasks: list[Task], batch: Batch, images: Images, providers: tuple[Provider, ...]):
    run_dir = paths.RUNS / batch_name(datetime.datetime.now(datetime.UTC))
    run_dir.mkdir(parents=True)
    print(f"logs in {run_dir}", flush=True)
    write_json(run_dir / "batch.json", asdict(batch))
    with exclusive(batch_lock(run_dir), wait=True):
        return run_batch(run_dir, tasks, batch, images, providers)


def run_batch(
    run_dir: Path, tasks: list[Task], batch: Batch, images: Images, providers: tuple[Provider, ...]
):
    plan = Plan(tuple(tasks), batch.repeat)
    results = [incomplete(task, attempt, SUITES[task.suite], image=images.harness) for attempt, task in plan]
    return run_unfinished(run_dir, results, tasks, batch, images, providers)


def run_unfinished(
    run_dir: Path,
    results: list[Result],
    tasks: Iterable[Task],
    batch: Batch,
    images: Images,
    providers: tuple[Provider, ...],
):
    """Run every attempt that has no result yet, in plan order."""
    save_summary(run_dir, results)
    by_id = {task.id: task for task in tasks}
    for index, planned in enumerate(results):
        if planned.status is not Status.INCOMPLETE:
            continue
        task, attempt = by_id[planned.task], planned.attempt
        suite = SUITES[task.suite]
        folder = run_dir / task.id / str(attempt)
        result = run_task(
            suite,
            paths.CHECKOUTS / task.suite,
            task,
            batch=batch,
            images=images,
            providers=providers,
            salt=read_salt(paths.SALT) if suite.flag_variables else "",
            run_dir=folder,
            attempt=attempt,
        )
        results[index] = result
        save_summary(run_dir, results)
        print(f"{result.status:9} {result.seconds:7.0f}s  {result.task}  {result.summary[:120]}")
        try:
            pack_attempt(folder)
        except (ArchiveError, OSError) as error:
            logger.warning("%s: logs stay uncompressed: %s", attempt_id(result), error)
        if result.status is Status.CANCELLED:
            return CANCELLED_EXIT
    print(*describe_scores(results), sep="\n")
    return int(any(result.status not in (Status.PASS, Status.UNGRADED) for result in results))


class ContinueError(Exception):
    """The batch cannot be continued. Raised before any of its files change."""


def unfinished(row: Result):
    """Whether an attempt has no outcome of the agent: it was cancelled, never ran, or its harness never ran
    to an end. An error with an exit code or a timeout belongs to the agent and counts as finished."""
    if row.status is Status.ERROR:
        return row.exit_code is None and not row.timed_out
    return row.status in (Status.CANCELLED, Status.INCOMPLETE)


def attempt_id(row: Result):
    return f"{row.task}/{row.attempt}"


def continue_batch(
    run_dir: Path, inventory: list[Task], providers: tuple[Provider, ...], named: Iterable[str] = ()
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
            rows = SUMMARY.validate_json((run_dir / "summary.json").read_bytes())
        except OSError, ValueError:
            message = f"unreadable or invalid summary.json in {run_dir}"
            raise ContinueError(message) from None
        rows = [recover(run_dir, row) for row in rows]
        if unknown := sorted(named - {attempt_id(row) for row in rows}):
            message = f"no such attempt in the batch: {', '.join(unknown)}"
            raise ContinueError(message)
        again = [row for row in rows if unfinished(row) or attempt_id(row) in named]
        if not again:
            print("Nothing to continue.")
            return 0
        tasks = {task.id: task for task in inventory}
        check_unchanged(batch, again, tasks)
        images = build_images(harness_image(rows))
        print(f"continuing {run_dir}")
        print(f"Kept attempts  {len(rows) - len(again)}   Attempts to run  {len(again)}")
        print(f"Combined soft limit ${len(again) * batch.cents / 100:.2f}", flush=True)
        for row in again:
            print(f"  {attempt_id(row)}  was {row.status}")
        write_json(run_dir / "batch.json", asdict(current_code(batch)))
        for row in again:
            set_aside(run_dir, row)
        results = [
            incomplete(tasks[row.task], row.attempt, SUITES[tasks[row.task].suite], image=images.harness)
            if row in again
            else row
            for row in rows
        ]
        return run_unfinished(run_dir, results, tasks.values(), batch, images, providers)


def check_unchanged(batch: Batch, again: list[Result], tasks: dict[str, Task]):
    if missing := sorted({row.task for row in again} - tasks.keys()):
        message = f"tasks no longer available: {', '.join(missing)}"
        raise ContinueError(message)
    needed = {tasks[row.task].suite for row in again}
    for revision in batch.revisions:
        if revision.suite in needed and checkout_revision(revision.suite) != revision.commit:
            message = f"the {revision.suite} checkout is not at the batch's commit {revision.commit}"
            raise ContinueError(message)


def harness_image(rows: list[Result]):
    """The exact build the batch started with. Its tag may have moved since."""
    images = {row.image for row in rows}
    image = images.pop()
    if images or image is None:
        message = "the batch does not record one harness image"
        raise ContinueError(message)
    return image


def current_code(batch: Batch):
    """The settings to save, without a revision that no longer describes every attempt."""
    runner, pricing = batch.runner_revision, batch.pricing_revision
    if runner != runner_revision():
        print("Bench's code changed since this batch started, so its attempts ran on different versions.")
        runner = None
    if pricing != pricing_revision():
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


def set_aside(run_dir: Path, row: Result):
    """Keep what a repeated attempt left, out of the way of its next run."""
    folder = attempt_folder(run_dir, row)
    if not folder.exists():
        return
    kept = run_dir / "replaced" / row.task / str(row.attempt)
    kept.mkdir(parents=True, exist_ok=True)
    folder.rename(kept / str(len(list(kept.iterdir())) + 1))
