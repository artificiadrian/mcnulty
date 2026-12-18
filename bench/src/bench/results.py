import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from statistics import mean, stdev

from pydantic import TypeAdapter

from bench.proxy import ROW, ResponseRow
from bench.suite import Model, Status, Task

CANCELLED_EXIT = 130
"""The exit code of a process stopped by Ctrl-C: 128 plus SIGINT."""


class Result(Model):
    """A run's outcome, saved as `result.json` and as a row of `summary.json`."""

    task: str
    attempt: int
    status: Status
    grade: Status | None
    """What the output earned, also when the harness failed. None when grading never ran."""
    submitted: bool | None
    """Whether the final reply contains the flag. None for suites without flags."""
    detail: str
    seconds: float
    exit_code: int | None
    usd: float | None = None
    """Model spending through the proxy at standard prices. None when the total is unknown."""
    image: str | None = None
    """The harness image's ID, which names the exact build. None when the run never got that far."""
    timed_out: bool = False
    """Bench's timeout stopped the harness. `exit_code` is then None."""


@dataclass(frozen=True, slots=True)
class Batch:
    """The settings every run of a batch shares, saved as `batch.json`."""

    image: str
    args: tuple[str, ...]
    cents: int
    timeout: float
    repeat: int
    name: str = ""
    """What the batch tries, set with `bench run --name`. Older batches have none."""


def batch_lock(run_dir: Path):
    """The lock `bench run` holds while it works on a batch."""
    return f"bench-batch-{run_dir.name}"


def incomplete(task: Task, attempt: int):
    return Result(
        task=task.id, attempt=attempt, status=Status.INCOMPLETE, grade=None, submitted=None,
        detail="no final result yet", seconds=0, exit_code=None,
    )  # fmt: skip


def spending(log: str):
    """The total cost in US dollars of the replies in a model proxy log."""
    total = 0
    for line in log.splitlines():
        row = ROW.validate_json(line)
        if isinstance(row, ResponseRow):
            if row.cost is None:
                message = f"unknown cost for model request {row.id}"
                raise ValueError(message)
            total += row.cost
    return total / 1e9


def write_json(path: Path, data: object):
    """Replace only after the new JSON is complete, including when a process dies mid-write."""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)


def save_summary(run_dir: Path, results: list[Result]):
    write_json(run_dir / "summary.json", [result.model_dump(mode="json") for result in results])


SUMMARY: TypeAdapter[tuple[Result, ...]] = TypeAdapter(tuple[Result, ...])


def load_summary(run_dir: Path):
    return SUMMARY.validate_json((run_dir / "summary.json").read_bytes())


def solve_rates(runs: Iterable[Result]):
    """Each suite's share of passes per task. Only `pass` and `fail` count."""
    passes: defaultdict[str, defaultdict[str, list[bool]]] = defaultdict(lambda: defaultdict(list))
    for run in runs:
        if run.status in (Status.PASS, Status.FAIL):
            passes[run.task.split("/")[0]][run.task].append(run.status == Status.PASS)
    return {suite: {task: mean(runs) for task, runs in tasks.items()} for suite, tasks in passes.items()}


def standard_error(values: list[float]):
    """The standard error of the mean over tasks, or None for a single task."""
    return stdev(values) / len(values) ** 0.5 if len(values) > 1 else None


def points(values: list[float], sign: str = ""):
    """The mean in percentage points, with its standard error over tasks when there are several."""
    error = standard_error(values)
    return f"{100 * mean(values):{sign}.1f}" + ("" if error is None else f" ± {100 * error:.1f}")


def describe_scores(results: list[Result]):
    """One line per suite. Suites are never added up, because their tasks differ in kind."""
    rates = solve_rates(results)
    lines = []
    for suite in dict.fromkeys(result.task.split("/")[0] for result in results):
        runs = [result for result in results if result.task.split("/")[0] == suite]
        scored = sum(run.status in (Status.PASS, Status.FAIL) for run in runs)
        unscored = f", {len(runs) - scored} runs not scored" if scored < len(runs) else ""
        if suite in rates:
            score = f"{points(list(rates[suite].values()))}% solved"
            lines.append(f"{suite}: {score}, {len(rates[suite])} tasks, {scored} runs{unscored}")
        else:
            lines.append(f"{suite}: no score{unscored}")
    return lines


def describe_difference(before: Iterable[Result], after: Iterable[Result]):
    """One line per suite with the mean change over the tasks both batches scored."""
    old, new = solve_rates(before), solve_rates(after)
    lines = []
    for suite in sorted(old.keys() & new.keys()):
        shared = sorted(old[suite].keys() & new[suite].keys())
        if shared:
            changes = [new[suite][task] - old[suite][task] for task in shared]
            lines.append(f"{suite}: {points(changes, '+')} points over {len(shared)} shared tasks")
    return lines
