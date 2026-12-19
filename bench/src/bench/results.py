import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from statistics import mean, stdev

from pydantic import Field, TypeAdapter

from bench.locks import BusyError, batch_lock, exclusive
from bench.proxy.records import ROW, ModelKey, RequestRow, ResponseRow
from bench.suites.base import Answer, Model, Status, Task

CANCELLED_EXIT = 130
"""The exit code of a process stopped by Ctrl-C: 128 plus SIGINT."""


class Result(Model):
    """A run's outcome, saved as `result.json` and as a row of `summary.json`."""

    task: str = Field(pattern=r"^[\w-][\w.-]*/[\w-][\w.-]*(/[\w-][\w.-]*)?$")
    answer: Answer
    attempt: int = Field(strict=True, gt=0)
    status: Status
    grade: Status | None
    """What the output earned, also when the harness failed. None when grading never ran."""
    submitted: bool | None
    """Whether the saved answer contains the flag. None when unavailable or inapplicable."""
    answer_present: bool | None = None
    """Whether an answer file was found. None when it could not be checked."""
    detail: str
    seconds: float
    exit_code: int | None
    usd: float | None = None
    """Model spending through the proxy at standard prices. None when the total is unknown."""
    image: str | None = None
    """The harness image's ID, which names the exact build. None when the run never got that far."""
    coverage: tuple[str, ...] = ()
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


def incomplete(task: Task, attempt: int, answer: Answer):
    return Result(
        task=task.id, answer=answer, attempt=attempt, status=Status.INCOMPLETE, grade=None, submitted=None,
        detail="no final result yet", seconds=0, exit_code=None,
    )  # fmt: skip


@dataclass(frozen=True, slots=True)
class Ledger:
    projected: int
    count: int
    usd: float

    def suffix(self, lines: Iterable[str]):
        """Read only after the entire log has passed validation."""
        for line in islice(lines, self.projected, self.count):
            yield ROW.validate_json(line)


def ledger(lines: Iterable[str], *, projected: int):
    """Validate all charges without retaining the request or response bodies."""
    total = 0
    expected = 1
    pending: dict[int, ModelKey] = {}
    count = 0
    for line in lines:
        count += 1
        row = ROW.validate_json(line)
        if isinstance(row, RequestRow):
            if row.id != expected:
                message = f"expected model request {expected}, got {row.id}"
                raise ValueError(message)
            pending[row.id] = row.key
            expected += 1
            continue
        if isinstance(row, ResponseRow):
            if pending.pop(row.id, None) != row.key:
                message = f"unmatched model response {row.id}"
                raise ValueError(message)
            if row.cost is None:
                message = f"unknown cost for model request {row.id}"
                raise ValueError(message)
            total += row.cost
        if row.spent != total:
            message = "proxy spending disagrees with recorded charges"
            raise ValueError(message)
    if pending:
        message = f"missing response for model request {next(iter(pending))}"
        raise ValueError(message)
    if not 0 <= projected <= count:
        message = "projection exceeds verified log"
        raise ValueError(message)
    return Ledger(projected, count, total / 1e9)


def write_json(path: Path, data: object):
    """Replace only after the new JSON is complete, including when a process dies mid-write."""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)


def save_summary(run_dir: Path, results: list[Result]):
    write_json(run_dir / "summary.json", [result.model_dump(mode="json") for result in results])


SUMMARY: TypeAdapter[tuple[Result, ...]] = TypeAdapter(tuple[Result, ...])


@dataclass(frozen=True, slots=True)
class Snapshot:
    folder: Path
    rows: tuple[Result, ...]
    live: bool


def attempt_folder(folder: Path, row: Result):
    path = folder / row.task / str(row.attempt)
    if path.resolve() != folder.resolve() / row.task / str(row.attempt):
        message = "attempt directory contains a link"
        raise ValueError(message)
    return path


def recover(folder: Path, row: Result):
    if row.status != Status.INCOMPLETE:
        return row
    try:
        path = attempt_folder(folder, row) / "result.json"
        if not path.is_file(follow_symlinks=False):
            return row
        saved = Result.model_validate_json(path.read_bytes())
    except ValueError, OSError:
        return row
    if (saved.task, saved.attempt, saved.answer) != (row.task, row.attempt, row.answer):
        return row
    return saved if saved.status != Status.INCOMPLETE else row


def snapshot(folder: Path):
    rows = SUMMARY.validate_json((folder / "summary.json").read_bytes())
    if all(row.status != Status.INCOMPLETE for row in rows):
        return Snapshot(folder, rows, live=False)
    try:
        with exclusive(batch_lock(folder), wait=False):
            return Snapshot(folder, tuple(recover(folder, row) for row in rows), live=False)
    except BusyError:
        return Snapshot(folder, rows, live=True)


def load_summary(run_dir: Path):
    return snapshot(run_dir).rows


class TaskScore(Model):
    rate: float | None
    before: float | None
    change: float | None


class Score(Model):
    suite: str
    solved: float | None
    error: float | None
    """The standard error over tasks."""
    tasks: int
    scored: int
    # The CLI also reports run counts.
    scored_runs: int = Field(exclude=True)
    unscored_runs: int = Field(exclude=True)


class Difference(Model):
    suite: str
    change: float
    error: float | None
    shared: int


class Scores(Model):
    tasks: dict[str, TaskScore]
    suites: list[Score]
    differences: list[Difference]


def scored(status: str):
    return status in (Status.PASS, Status.FAIL)


def attempts(results: Iterable[Result]):
    """Every task stays in the report. Only passes and failures contribute to its score."""
    groups: defaultdict[str, list[bool]] = defaultdict(list)
    for result in results:
        task = groups[result.task]
        if scored(result.status):
            task.append(result.status == Status.PASS)
    return groups


def standard_error(values: list[float]):
    """The standard error of the mean over tasks, or None for a single task."""
    return stdev(values) / len(values) ** 0.5 if len(values) > 1 else None


def scores(results: Iterable[Result], baseline: Iterable[Result] = ()):
    """Count each task once in its suite. Pair changes only where both batches scored the task."""
    old = attempts(baseline)
    by_suite: defaultdict[str, list[Result]] = defaultdict(list)
    for result in results:
        by_suite[result.task.partition("/")[0]].append(result)

    tasks: dict[str, TaskScore] = {}
    suites: list[Score] = []
    differences: list[Difference] = []
    for suite, runs in by_suite.items():
        rates: list[float] = []
        changes: list[float] = []
        scored = 0
        grouped = attempts(runs)
        for task, outcomes in grouped.items():
            scored += len(outcomes)
            rate = mean(outcomes) if outcomes else None
            before = mean(old[task]) if old.get(task) else None
            change = rate - before if rate is not None and before is not None else None
            tasks[task] = TaskScore(rate=rate, before=before, change=change)
            if rate is not None:
                rates.append(rate)
            if change is not None:
                changes.append(change)
        suites.append(
            Score(
                suite=suite, solved=mean(rates) if rates else None, error=standard_error(rates),
                tasks=len(grouped), scored=len(rates), scored_runs=scored, unscored_runs=len(runs) - scored,
            )
        )  # fmt: skip
        if changes:
            differences.append(
                Difference(
                    suite=suite, change=mean(changes), error=standard_error(changes), shared=len(changes)
                )
            )
    return Scores(tasks=tasks, suites=suites, differences=sorted(differences, key=lambda row: row.suite))


def points(value: float, error: float | None, sign: str = ""):
    return f"{100 * value:{sign}.1f}" + ("" if error is None else f" ± {100 * error:.1f}")


def describe_scores(results: list[Result]):
    """One line per suite. Suites are never added up, because their tasks differ in kind."""
    lines: list[str] = []
    for row in scores(results).suites:
        unscored = f", {row.unscored_runs} runs not scored" if row.unscored_runs else ""
        if row.solved is None:
            lines.append(f"{row.suite}: no score{unscored}")
        else:
            score = f"{points(row.solved, row.error)}% solved"
            lines.append(f"{row.suite}: {score}, {row.scored} tasks, {row.scored_runs} runs{unscored}")
    return lines


def describe_difference(before: Iterable[Result], after: Iterable[Result]):
    """One line per suite with the mean change over the tasks both batches scored."""
    return [
        f"{row.suite}: {points(row.change, row.error, '+')} points over {row.shared} shared tasks"
        for row in scores(after, before).differences
    ]
