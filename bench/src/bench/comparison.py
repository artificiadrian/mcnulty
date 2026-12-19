"""Comparable samples for the command and dashboard. Only turn counts need a timeline."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from statistics import mean

from bench.results import (
    Difference,
    Exclusions,
    Result,
    Scores,
    Sensitivity,
    describe_difference,
    points,
    scored,
)
from bench.suites.base import Model, Status


class Average(Model):
    value: float
    solved: float
    runs: int


class Pair(Model):
    shared: int
    before: Average
    after: Average


class SuiteChange(Difference):
    cost: Pair | None
    turns: Pair | None


class Spending(Model):
    usd: float
    unknown: int
    runs: int


class ExcludedSpend(Model):
    suite: str
    status: Status
    before: Spending
    after: Spending


class Comparison(Model):
    suites: tuple[SuiteChange, ...]
    cost: Pair | None
    turns: Pair | None
    spending: tuple[ExcludedSpend, ...]
    sensitivity: tuple[Sensitivity, ...]
    exclusions: tuple[Exclusions, ...]
    conditions: tuple[str, ...]


def average(values: list[Average]):
    return Average(
        value=mean(item.value for item in values),
        solved=mean(item.solved for item in values),
        runs=sum(item.runs for item in values),
    )


def task_means(observations: Iterable[tuple[str, bool, float]]):
    """Average attempts first so additional repeats never give a task extra weight."""
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for task, passed, value in observations:
        grouped[task].append(Average(value=value, solved=passed, runs=1))
    return {task: average(group) for task, group in grouped.items()}


def costs(rows: Iterable[Result]):
    return task_means(
        (row.task, row.status == Status.PASS, row.usd)
        for row in rows
        if scored(row.status) and row.usd is not None
    )


def suite_means(tasks: dict[str, Average]):
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for task, value in tasks.items():
        grouped[task.partition("/")[0]].append(value)
    return {suite: average(group) for suite, group in grouped.items()}


def paired(old: dict[str, Average], new: dict[str, Average], suite: str | None = None):
    tasks = [task for task in old.keys() & new.keys() if suite is None or task.startswith(f"{suite}/")]
    if not tasks:
        return None
    return Pair(
        shared=len(tasks),
        before=average([old[task] for task in tasks]),
        after=average([new[task] for task in tasks]),
    )


def excluded_spend(rows: Iterable[Result]):
    grouped: defaultdict[tuple[str, Status], list[float | None]] = defaultdict(list)
    for row in rows:
        if row.status in (Status.ERROR, Status.CANCELLED):
            grouped[row.task.partition("/")[0], row.status].append(row.usd)
    return {
        key: Spending(usd=sum(x for x in group if x is not None), unknown=group.count(None), runs=len(group))
        for key, group in grouped.items()
    }


def spending_changes(before: Iterable[Result], after: Iterable[Result]):
    left, right = excluded_spend(before), excluded_spend(after)
    empty = Spending(usd=0, unknown=0, runs=0)
    return tuple(
        ExcludedSpend(suite=key[0], status=key[1], before=left.get(key, empty), after=right.get(key, empty))
        for key in sorted(left.keys() | right.keys())
    )


def suite_changes(
    scores: Scores,
    old_cost: dict[str, Average],
    new_cost: dict[str, Average],
    old_turns: dict[str, Average],
    new_turns: dict[str, Average],
):
    return tuple(
        SuiteChange(
            suite=row.suite,
            before=row.before,
            after=row.after,
            change=row.change,
            error=row.error,
            shared=row.shared,
            before_runs=row.before_runs,
            after_runs=row.after_runs,
            cost=paired(old_cost, new_cost, row.suite),
            turns=paired(old_turns, new_turns, row.suite),
        )
        for row in scores.differences
    )


def dollars(usd: float):
    return "<$0.0001" if 0 < usd < 0.0001 else f"${usd:.4f}"


def sample(label: str, pair: Pair | None, row: Difference, display: Callable[[float], str]):
    if not pair:
        return (
            f"  {label} unavailable on {row.shared} shared tasks (0/{row.before_runs} → 0/{row.after_runs})"
        )
    left, right = pair.before, pair.after
    return (
        f"  {label} {display(left.value)} → {display(right.value)}, "
        f"solved {left.solved:.1%} → {right.solved:.1%} on {pair.shared} shared tasks, "
        f"{left.runs}/{row.before_runs} → {right.runs}/{row.after_runs} scored runs"
    )


def spending_label(item: Spending):
    return f"{dollars(item.usd)} known, {item.unknown} unknown of {item.runs}"


def describe_comparison(comparison: Comparison):
    if not comparison.suites:
        yield "no task was scored in both batches"
    for row in comparison.suites:
        yield describe_difference(row)
        yield sample("Cost", row.cost, row, dollars)
        yield sample("Turns", row.turns, row, lambda n: f"{n:.1f}")
    for item in comparison.sensitivity:
        line = (
            f"{item.suite} gaps on {item.shared} shared planned tasks: "
            f"{item.before_gaps}/{item.before_runs} → {item.after_gaps}/{item.after_runs}"
        )
        if bounds := item.bounds:
            low, high = points(bounds.low, None, "+"), points(bounds.high, None, "+")
            line += f", possible change {low} to {high} points"
        yield line
    for spend in comparison.spending:
        yield (
            f"{spend.suite} {spend.status} spending: "
            f"{spending_label(spend.before)} → {spending_label(spend.after)}"
        )
    for skipped in comparison.exclusions:
        yield (
            f"{skipped.suite} exclusions: {skipped.baseline_only} baseline only, "
            f"{skipped.batch_only} batch only, shared but unscored "
            f"{skipped.baseline_unscored} baseline, {skipped.batch_unscored} batch"
        )
    for line in comparison.conditions:
        yield line if line.isprintable() else ascii(line)
