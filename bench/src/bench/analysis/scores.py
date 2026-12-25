"""Pass rates per task and suite, and their change between two batches."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from statistics import mean, stdev

from pydantic import Field, computed_field

from bench.records import Record, frozen
from bench.saved.attempts import Result, solved
from bench.suites.base import suite_of
from bench.verdicts import Status


class TaskScore(Record):
    rate: float | None
    before: float | None

    @computed_field
    @property
    def change(self) -> float | None:
        if self.rate is None or self.before is None:
            return None
        return self.rate - self.before


class Score(Record):
    suite: str
    solved: float | None
    error: float | None
    """The standard error over tasks."""
    tasks: int
    scored: int
    # The CLI also reports run counts.
    scored_runs: int = Field(exclude=True)
    unscored_runs: int = Field(exclude=True)


class Difference(Record):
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


class Exclusions(Record):
    suite: str
    baseline_only: int
    batch_only: int
    baseline_unscored: int
    batch_unscored: int


@dataclass(frozen=True, slots=True)
class Scores:
    tasks: frozendict[str, TaskScore]
    suites: tuple[Score, ...]
    differences: tuple[Difference, ...]
    exclusions: tuple[Exclusions, ...]


def scored(status: str):
    return status in (Status.PASS, Status.FAIL)


def attempts(results: Iterable[Result]):
    """Every task stays in the report. Only passes and failures contribute to its score."""
    groups: defaultdict[str, list[bool]] = defaultdict(list)
    for result in results:
        task = groups[result.planned.task]
        if scored(result.status):
            task.append(solved(result))
    return groups


def standard_error(values: list[float]):
    """The standard error of the mean over tasks, or None for a single task."""
    return stdev(values) / len(values) ** 0.5 if len(values) > 1 else None


def by_suite(results: Iterable[Result]):
    groups: defaultdict[str, list[Result]] = defaultdict(list)
    for result in results:
        groups[suite_of(result.planned.task)].append(result)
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
        tasks=frozen(tasks),
        suites=tuple(suites),
        differences=tuple(sorted(differences, key=lambda row: row.suite)),
        exclusions=tuple(exclusions),
    )
