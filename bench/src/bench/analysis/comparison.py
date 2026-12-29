"""Comparable samples for the command and dashboard. Only turn counts need a timeline."""

from collections import defaultdict
from collections.abc import Iterable, Set
from dataclasses import dataclass
from statistics import mean

from bench.analysis.conditions import RunningSide, conditions, identities, running_side
from bench.analysis.delivery import Delivery, Spending, delivery, spending
from bench.analysis.digest import RunFacts
from bench.analysis.scores import Difference, Exclusions, Scores, by_suite
from bench.contract import Answer
from bench.records import Record, frozen
from bench.saved.attempts import Graded, Result, solved, submission_of
from bench.saved.batches import Batch, Snapshot, read_settings
from bench.suites.base import suite_of
from bench.verdicts import Status, Submission


class Average(Record):
    value: float
    solved: float
    runs: int


class Pair(Record):
    shared: int
    before: Average
    after: Average


class Submissions(Record):
    sample: Pair | None
    before_unknown: int
    after_unknown: int


class SuiteChange(Record):
    score: Difference
    submissions: Submissions | None
    cost: Pair | None
    turns: Pair | None


class ExcludedSpend(Record):
    suite: str
    status: Status
    before: Spending
    after: Spending


class Attempt(Record):
    attempt: int
    status: Status


class Comparison(Record):
    running: RunningSide | None
    unread: int
    """How many timelines are still read. Until none is left, turns and models are not compared."""
    baseline: frozendict[str, tuple[Attempt, ...]]
    suites: tuple[SuiteChange, ...]
    cost: Pair | None
    turns: Pair | None
    spending: tuple[ExcludedSpend, ...]
    delivery: tuple[Delivery, ...]
    exclusions: tuple[Exclusions, ...]
    conditions: tuple[str, ...]


def baseline_attempts(rows: Iterable[Result], scores: Scores):
    changed = {task for task, score in scores.tasks.items() if score.change}
    grouped: defaultdict[str, list[Attempt]] = defaultdict(list)
    for row in rows:
        planned = row.planned
        if planned.task in changed:
            grouped[planned.task].append(Attempt(attempt=planned.attempt, status=row.status))
    return frozen({task: tuple(attempts) for task, attempts in grouped.items()})


def average(values: list[Average]):
    return Average(
        value=mean(item.value for item in values),
        solved=mean(item.solved for item in values),
        runs=sum(item.runs for item in values),
    )


type Means = frozendict[str, Average]


def task_means(observations: Iterable[tuple[str, bool, float]]):
    """Average attempts first so additional repeats never give a task extra weight."""
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for task, passed, value in observations:
        grouped[task].append(Average(value=value, solved=passed, runs=1))
    return frozen({task: average(group) for task, group in grouped.items()})


def costs(rows: Iterable[Result]):
    return task_means(
        (row.planned.task, solved(row), charges.usd)
        for row in rows
        if isinstance(row, Graded) and (charges := row.evidence.charges)
    )


def suite_means(tasks: Means):
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for task, value in tasks.items():
        grouped[suite_of(task)].append(value)
    return frozen({suite: average(group) for suite, group in grouped.items()})


def paired(old: Means, new: Means, suite: str | None = None):
    tasks = [task for task in old.keys() & new.keys() if suite is None or task.startswith(f"{suite}/")]
    if not tasks:
        return None
    return Pair(
        shared=len(tasks),
        before=average([old[task] for task in tasks]),
        after=average([new[task] for task in tasks]),
    )


def excluded_spend(rows: Iterable[Result]):
    grouped: defaultdict[tuple[str, Status], list[Result]] = defaultdict(list)
    for row in rows:
        if row.status in (Status.ERROR, Status.CANCELLED):
            grouped[suite_of(row.planned.task), row.status].append(row)
    return {key: spending(group) for key, group in grouped.items()}


def spending_changes(before: Iterable[Result], after: Iterable[Result]):
    left, right = excluded_spend(before), excluded_spend(after)
    empty = Spending(usd=0, lost_usd=0, unknown=0, runs=0)
    return tuple(
        ExcludedSpend(suite=key[0], status=key[1], before=left.get(key, empty), after=right.get(key, empty))
        for key in sorted(left.keys() | right.keys())
    )


def submission_rates(rows: list[Result]):
    return task_means(
        (row.planned.task, solved(row), report is Submission.CORRECT)
        for row in rows
        if (report := submission_of(row))
    )


def compare_submissions(before: list[Result], after: list[Result]):
    if any(row.planned.answer is not Answer.FLAG for row in before + after):
        return None
    return Submissions(
        sample=paired(submission_rates(before), submission_rates(after)),
        before_unknown=sum(submission_of(row) is None for row in before),
        after_unknown=sum(submission_of(row) is None for row in after),
    )


def shared_runs(rows: Iterable[Result], scores: Scores):
    return by_suite(
        row
        for row in rows
        if isinstance(row, Graded)
        and (score := scores.tasks.get(row.planned.task))
        and score.change is not None
    )


def suite_changes(
    scores: Scores,
    before: Iterable[Result],
    after: Iterable[Result],
    *,
    cost: tuple[Means, Means],
    turns: tuple[Means, Means],
):
    old, new = shared_runs(before, scores), shared_runs(after, scores)
    return tuple(
        SuiteChange(
            score=row,
            cost=paired(*cost, row.suite),
            turns=paired(*turns, row.suite),
            submissions=compare_submissions(old[row.suite], new[row.suite]),
        )
        for row in scores.differences
    )


# The observed models of each compared task.
type Models = Iterable[Set[str | None]]


def observed_models(runs: Iterable[tuple[Result, RunFacts | None]]):
    """The models each task's scored runs called. None stands for a run without a known model."""
    models: defaultdict[str, set[str | None]] = defaultdict(set)
    for row, facts in runs:
        if isinstance(row, Graded) and facts:
            models[row.planned.task].update(facts.models or (None,))
    return frozen({task: frozenset(names) for task, names in models.items()})


def model_notes(scores: Scores, sample: Pair | None, old: Models, new: Models):
    """`old` and `new` hold the models of the tasks whose turns are compared."""
    tasks = sum(row.shared for row in scores.differences)
    if not sample:
        if tasks:
            yield f"Model comparison covers 0/{tasks} paired tasks"
        return
    left_runs = sum(row.before_runs for row in scores.differences)
    right_runs = sum(row.after_runs for row in scores.differences)
    if sample.before.runs < left_runs or sample.after.runs < right_runs:
        yield (
            f"Model comparison covers {sample.shared}/{tasks} paired tasks, "
            f"{sample.before.runs}/{left_runs} → {sample.after.runs}/{right_runs} scored runs"
        )
    # A partial timeline can still identify a model, even when its turn count is unusable.
    left = set[str | None]().union(*old)
    right = set[str | None]().union(*new)
    if left != right or len(left) != 1 or None in left:
        yield f"Observed models on paired tasks {identities(left)} → {identities(right)}"


type Runs = tuple[tuple[Result, RunFacts | None], ...]
"""Each run with what its timeline says. None while that is still read."""


def priced(row: Result):
    """Whether a run's turns can be compared, if its timeline is complete."""
    return isinstance(row, Graded) and row.evidence.charges is not None


def turn_counts(runs: Runs):
    """Of the scored runs whose cost and turns are both known."""
    return task_means(
        (row.planned.task, solved(row), facts.digest.turns)
        for row, facts in runs
        if priced(row) and facts and complete(facts)
    )


def complete(facts: RunFacts):
    """Whether a run's timeline is there without a gap."""
    return bool(facts.digest.started and not facts.digest.coverage)


@dataclass(frozen=True, slots=True)
class Side:
    """One batch of a comparison."""

    batch: Snapshot
    settings: Batch | None
    runs: Runs
    models: frozendict[str, frozenset[str | None]]
    cost: Means
    turns: Means


def paired_rows(baseline: Snapshot, after: Snapshot):
    """The runs of a baseline whose timelines a comparison needs. Reading one is slow."""
    tasks = {row.planned.task for row in after.rows if priced(row)}
    return [row for row in baseline.rows if row.planned.task in tasks and priced(row)]


def describe_side(batch: Snapshot, runs: Runs):
    """A batch with what the timelines of `runs` say."""
    return Side(
        batch=batch,
        settings=read_settings(batch.folder),
        runs=runs,
        models=observed_models(runs),
        cost=costs(batch.rows),
        turns=turn_counts(runs),
    )


def compare(before: Side, after: Side, scoring: Scores):
    old, new = before.batch, after.batch
    unread = sum(facts is None for row, facts in before.runs + after.runs if priced(row))
    empty: Means = frozendict()
    # Means over the runs read so far would change under the reader.
    turns = (empty, empty) if unread else (before.turns, after.turns)
    sample = paired(*turns)
    shared = before.turns.keys() & after.turns.keys()
    notes = (
        *conditions(old, new, before.settings, after.settings),
        *(
            ()
            if unread
            else model_notes(
                scoring,
                sample,
                [before.models[task] for task in shared],
                [after.models[task] for task in shared],
            )
        ),
    )
    return Comparison(
        running=running_side(old, new),
        unread=unread,
        baseline=baseline_attempts(old.rows, scoring),
        suites=suite_changes(scoring, old.rows, new.rows, cost=(before.cost, after.cost), turns=turns),
        cost=paired(before.cost, after.cost),
        turns=sample,
        spending=spending_changes(old.rows, new.rows),
        delivery=delivery(old, new, before.settings, after.settings),
        exclusions=scoring.exclusions,
        conditions=notes,
    )
