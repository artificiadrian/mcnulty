import json
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from itertools import islice
from pathlib import Path
from statistics import mean, stdev
from sys import float_info
from types import MappingProxyType
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    Field,
    StrictBool,
    TypeAdapter,
    computed_field,
    model_validator,
)
from pydantic.dataclasses import dataclass as checked_dataclass

from bench.locks import BusyError, batch_lock, exclusive
from bench.proxy.records import ROW, ModelKey, ProxyDiagnostics, RequestRow, ResponseRow
from bench.suites.base import Answer, MatchSource, Model, Status, Task, suite_of
from bench.suites.suite import Suite

CANCELLED_EXIT = 130
"""The exit code of a process stopped by Ctrl-C: 128 plus SIGINT."""


class StopReason(StrEnum):
    """Optional categories a harness can report independently of Bench's observations."""

    COMPLETED = "completed"
    TURN_LIMIT = "turn_limit"
    TIME_LIMIT = "time_limit"
    COST_LIMIT = "cost_limit"
    CONTEXT_LIMIT = "context_limit"
    INTERPRETER_LOST = "interpreter_lost"
    REFUSAL = "refusal"
    INCOMPLETE = "incomplete"
    INVALID_ARGUMENTS = "invalid_arguments"
    CANCELLED = "cancelled"
    ERROR = "error"


# The dashboard must be able to represent every saved count exactly.
type PositiveCount = Annotated[int, Field(strict=True, gt=0, le=2**53 - 1)]
type Seconds = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]


class Result(Model):
    """A run's outcome, saved as `result.json` and as a row of `summary.json`."""

    task: str = Field(pattern=r"^[\w-][\w.-]*/[\w-][\w.-]*(/[\w-][\w.-]*)?$")
    answer: Answer
    has_grader: StrictBool | None = None
    """Whether the suite supplied a pass/fail grader when planned. Absent in older summaries."""
    attempt: PositiveCount
    status: Status
    grade: Status | None
    """What the output earned, also when the harness failed. None when grading never ran."""
    match_source: MatchSource | None = None
    """First matching source in grading order, independent of discovery time."""
    stop_reason: StopReason | None = None
    """Harness self-report. Never used for grading or billing."""
    submitted: StrictBool | None
    """Whether the last nonblank report line is the flag. None when unavailable or inapplicable."""
    answer_present: StrictBool | None = None
    """Whether an answer file was found. None when it could not be checked."""
    reason: str = ""
    """What decided the status, used to group runs. Empty in older results."""
    detail: str
    """Whatever else happened."""
    seconds: float = Field(strict=True, ge=0, allow_inf_nan=False)
    exit_code: int | None = Field(strict=True, ge=0, le=255)
    # Spending totals convert each charge to nanodollars before summing.
    usd: float | None = Field(default=None, strict=True, ge=0, lt=float_info.max / 1e9)
    """Model spending through the proxy at standard prices. None when the total is unknown."""
    lost_usd: float = Field(default=0, strict=True, ge=0, allow_inf_nan=False)
    """The part of `usd` that counts lost replies at their highest possible price, so `usd` is at most."""
    proxy: ProxyDiagnostics | None = None
    image: str | None = None
    """The harness image's ID, which names the exact build. None when the build is unknown."""
    coverage: tuple[str, ...] = ()
    timed_out: StrictBool = False
    """Bench's timeout stopped the harness. `exit_code` is then None."""

    @property
    def summary(self):
        return "; ".join(filter(None, (self.reason, self.detail)))

    @model_validator(mode="after")
    def consistent_verdict(self) -> Self:
        if self.lost_usd > (self.usd or 0):
            message = "lost replies cannot cost more than the total"
            raise ValueError(message)
        if self.timed_out and self.exit_code is not None:
            message = "a timeout cannot have an exit code"
            raise ValueError(message)
        if scored(self.status) and self.exit_code not in (0, None):
            message = "a nonzero exit code cannot be scored"
            raise ValueError(message)
        if self.has_grader is False and (scored(self.status) or self.grade in (Status.PASS, Status.FAIL)):
            message = "an ungraded suite cannot have a pass or fail verdict"
            raise ValueError(message)
        if self.match_source is not None:
            if self.answer != Answer.FLAG or self.grade != Status.PASS:
                message = "a match source requires a passing flag grade"
                raise ValueError(message)
            if self.match_source == MatchSource.ANSWER and self.answer_present is not True:
                message = "a report match requires a saved report"
                raise ValueError(message)
            if self.submitted and self.match_source != MatchSource.ANSWER:
                message = "a submission must match in the report"
                raise ValueError(message)
        if self.submitted and self.answer_present is False:
            message = "a missing answer cannot contain the flag"
            raise ValueError(message)
        if self.status in (Status.PASS, Status.FAIL) and self.grade not in (None, self.status):
            message = "scored result disagrees with grade"
            raise ValueError(message)
        if self.submitted and (self.grade == Status.FAIL or self.status == Status.FAIL):
            message = "a submitted flag cannot fail its grade"
            raise ValueError(message)
        return self


@dataclass(frozen=True, slots=True)
class Revision:
    suite: str
    commit: str | None


type SourceRevision = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


BATCH_NAME = re.compile(r"\d{8}-\d{6}-\d{6}")


def batch_name(time: datetime):
    """The folder of a batch that starts at `time`. The dashboard lists only names that match BATCH_NAME."""
    return time.astimezone(UTC).strftime("%Y%m%d-%H%M%S-%f")


@checked_dataclass(frozen=True, slots=True)
class Batch:
    """The settings every run of a batch shares, saved as `batch.json`."""

    image: str
    args: tuple[str, ...]
    cents: PositiveCount
    timeout: Seconds
    repeat: PositiveCount
    name: str = ""
    """What the batch tries, set with `bench run --name`. Older batches have none."""
    runtime: str | None = None
    """Empty for Docker's default. None when the runtime was not recorded."""
    revisions: tuple[Revision, ...] = ()
    runner_revision: SourceRevision | None = None
    """None when unknown, or when the batch was continued with other code."""
    pricing_revision: SourceRevision | None = None

    def __post_init__(self):
        if len({row.suite for row in self.revisions}) != len(self.revisions):
            message = "duplicate suite revision"
            raise ValueError(message)


def incomplete(task: Task, attempt: int, suite: Suite, *, image: str | None = None):
    return Result(
        task=task.id, answer=suite.answer, has_grader=suite.has_grader, attempt=attempt,
        status=Status.INCOMPLETE, grade=None, submitted=None, reason="no final result yet", detail="",
        seconds=0, exit_code=None, image=image,
    )  # fmt: skip


@dataclass(frozen=True, slots=True)
class Ledger:
    projected: int
    count: int
    usd: float | None
    lost_usd: float

    def suffix(self, lines: Iterable[str]):
        """Read only after the entire log has passed validation."""
        for line in islice(lines, self.projected, self.count):
            yield ROW.validate_json(line)


def ledger(lines: Iterable[str], *, projected: int):
    """Validate all charges without retaining the request or response bodies."""
    total = 0
    lost = 0
    uncertain = False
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
                uncertain = True
            else:
                total += row.cost
                lost += row.cost if row.lost else 0
        if row.spent != total:
            message = "proxy spending disagrees with recorded charges"
            raise ValueError(message)
    if pending:
        message = f"missing response for model request {next(iter(pending))}"
        raise ValueError(message)
    if not 0 <= projected <= count:
        message = "projection exceeds verified log"
        raise ValueError(message)
    if uncertain:
        return Ledger(projected, count, None, 0)
    return Ledger(projected, count, total / 1e9, lost / 1e9)


def write_json(path: Path, data: object):
    """Replace only after the new JSON is complete, including when a process dies mid-write."""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)


def save_summary(run_dir: Path, results: list[Result]):
    write_json(run_dir / "summary.json", [result.model_dump(mode="json") for result in results])


def unique_attempts(rows: tuple[Result, ...]):
    if len({(row.task, row.attempt) for row in rows}) != len(rows):
        message = "duplicate attempt in summary"
        raise ValueError(message)
    return rows


SUMMARY: TypeAdapter[tuple[Result, ...]] = TypeAdapter(
    Annotated[tuple[Result, ...], AfterValidator(unique_attempts)]
)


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
    if row.image is not None and saved.image != row.image:
        return row
    if (saved.task, saved.attempt, saved.answer, saved.has_grader) != (
        row.task,
        row.attempt,
        row.answer,
        row.has_grader,
    ):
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

    @computed_field
    @property
    def change(self) -> float | None:
        if self.rate is None or self.before is None:
            return None
        return self.rate - self.before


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
    before: float
    after: float
    error: float | None
    shared: int
    before_runs: int
    after_runs: int

    @computed_field
    @property
    def change(self) -> float:
        return self.after - self.before


class Exclusions(Model):
    suite: str
    baseline_only: int
    batch_only: int
    baseline_unscored: int
    batch_unscored: int


@dataclass(frozen=True, slots=True)
class Scores:
    tasks: Mapping[str, TaskScore]
    suites: tuple[Score, ...]
    differences: tuple[Difference, ...]
    exclusions: tuple[Exclusions, ...]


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


def by_suite(results: Iterable[Result]):
    groups: defaultdict[str, list[Result]] = defaultdict(list)
    for result in results:
        groups[suite_of(result.task)].append(result)
    return groups


def excluded_tasks(suite: str, old: dict[str, list[bool]], new: dict[str, list[bool]]):
    shared = old.keys() & new.keys()
    return Exclusions(
        suite=suite,
        baseline_only=len(old) - len(shared),
        batch_only=len(new) - len(shared),
        baseline_unscored=sum(not old[task] for task in shared),
        batch_unscored=sum(not new[task] for task in shared),
    )


def scores(results: Iterable[Result], baseline: Iterable[Result] | None = None):
    """Count each task once in its suite. Pair changes only where both batches scored the task."""
    current = by_suite(results)
    previous = by_suite(baseline or ())
    tasks: dict[str, TaskScore] = {}
    suites: list[Score] = []
    differences: list[Difference] = []
    exclusions: list[Exclusions] = []
    for suite in current | previous:
        runs = current[suite]
        old, grouped = attempts(previous[suite]), attempts(runs)
        if baseline is not None:
            exclusions.append(excluded_tasks(suite, old, grouped))
        if not runs:
            continue
        rates: list[float] = []
        paired: dict[str, tuple[float, float]] = {}
        scored = 0
        for task, outcomes in grouped.items():
            scored += len(outcomes)
            rate = mean(outcomes) if outcomes else None
            before = mean(old[task]) if old.get(task) else None
            if rate is not None and before is not None:
                paired[task] = (before, rate)
            tasks[task] = TaskScore(rate=rate, before=before)
            if rate is not None:
                rates.append(rate)
        suites.append(
            Score(
                suite=suite, solved=mean(rates) if rates else None, error=standard_error(rates),
                tasks=len(grouped), scored=len(rates), scored_runs=scored, unscored_runs=len(runs) - scored,
            )
        )  # fmt: skip
        if paired:
            changes = [right - left for left, right in paired.values()]
            differences.append(
                Difference(
                    suite=suite,
                    before=mean(left for left, _ in paired.values()),
                    after=mean(right for _, right in paired.values()),
                    error=standard_error(changes),
                    shared=len(changes),
                    before_runs=sum(len(old[task]) for task in paired),
                    after_runs=sum(len(grouped[task]) for task in paired),
                )
            )
    return Scores(
        tasks=MappingProxyType(tasks),
        suites=tuple(suites),
        differences=tuple(sorted(differences, key=lambda row: row.suite)),
        exclusions=tuple(exclusions),
    )


def points(value: float, error: float | None, sign: str = ""):
    precision = ".1g" if 0 < abs(value) < 0.0005 else ".1f"
    return f"{100 * value:{sign}{precision}}" + ("" if error is None else f" ± {100 * error:.1f}")


def describe_scores(results: list[Result]):
    """One line per suite. Suites are never added up, because their tasks differ in kind."""
    lines: list[str] = []
    for row in scores(results).suites:
        unscored = f", {row.unscored_runs} runs not scored" if row.unscored_runs else ""
        if row.solved is None:
            lines.append(f"{row.suite}: no score{unscored}")
        else:
            score = f"{points(row.solved, row.error)}% solved" + (
                " (SE across tasks)" if row.error is not None else ""
            )
            lines.append(f"{row.suite}: {score}, {row.scored} tasks, {row.scored_runs} runs{unscored}")
    return lines


def describe_difference(row: Difference):
    return (
        f"{row.suite}: {row.before:.1%} → {row.after:.1%}, "
        f"{points(row.change, row.error, '+')} points over {row.shared} shared scored tasks"
        + (" (SE across tasks)" if row.error is not None else "")
    )
