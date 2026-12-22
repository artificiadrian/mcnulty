"""Plans a batch, previews it, and runs its attempts one after another."""

import datetime
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import product
from pathlib import Path

from bench import paths
from bench.dashboard.report import read_settings, settings_changes
from bench.execution.resources import Images, read_salt
from bench.execution.runner import run_task
from bench.locks import batch_lock, exclusive
from bench.results import (
    CANCELLED_EXIT,
    SUMMARY,
    Batch,
    describe_scores,
    incomplete,
    save_summary,
    write_json,
)
from bench.suites.base import Status, Task
from bench.suites.registry import SUITES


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


def run(tasks: list[Task], batch: Batch, images: Images):
    run_dir = paths.RUNS / datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S-%f")
    run_dir.mkdir(parents=True)
    print(f"logs in {run_dir}", flush=True)
    write_json(run_dir / "batch.json", asdict(batch))
    with exclusive(batch_lock(run_dir), wait=True):
        return run_batch(run_dir, tasks, batch, images)


def run_batch(run_dir: Path, tasks: list[Task], batch: Batch, images: Images):
    plan = Plan(tuple(tasks), batch.repeat)
    results = [incomplete(task, attempt, SUITES[task.suite], image=images.harness) for attempt, task in plan]
    save_summary(run_dir, results)
    for index, (attempt, task) in enumerate(plan):
        suite = SUITES[task.suite]
        result = run_task(
            suite,
            paths.CHECKOUTS / task.suite,
            task,
            batch=batch,
            images=images,
            salt=read_salt(paths.SALT) if suite.flag_variables else "",
            run_dir=run_dir / task.id / str(attempt),
            attempt=attempt,
        )
        results[index] = result
        save_summary(run_dir, results)
        print(f"{result.status:9} {result.seconds:7.0f}s  {result.task}  {result.summary[:120]}")
        if result.status is Status.CANCELLED:
            return CANCELLED_EXIT
    print(*describe_scores(results), sep="\n")
    return int(any(result.status not in (Status.PASS, Status.UNGRADED) for result in results))
