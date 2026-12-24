"""Comparable samples for the command and dashboard. Only turn counts need a timeline."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from statistics import mean
from typing import Literal

from bench.attempts import Result, charges_of, solved, verdict_of
from bench.delivery import Delivery, Limits, Outcomes, Spending, spending
from bench.frozen import frozen
from bench.results import (
    Difference,
    Exclusions,
    Scores,
    by_suite,
    describe_difference,
    points,
    scored,
)
from bench.suites.base import Answer, Model, Status, Submission, suite_of


class Average(Model):
    value: float
    solved: float
    runs: int


class Pair(Model):
    shared: int
    before: Average
    after: Average


class Submissions(Model):
    sample: Pair | None
    before_unknown: int
    after_unknown: int


class SuiteChange(Model):
    score: Difference
    submissions: Submissions | None
    cost: Pair | None
    turns: Pair | None


class ExcludedSpend(Model):
    suite: str
    status: Status
    before: Spending
    after: Spending


class Attempt(Model):
    attempt: int
    status: Status


type RunningSide = Literal["Baseline", "Batch", "Both batches"]


class Comparison(Model):
    running: RunningSide | None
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


def task_means(observations: Iterable[tuple[str, bool, float]]):
    """Average attempts first so additional repeats never give a task extra weight."""
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for task, passed, value in observations:
        grouped[task].append(Average(value=value, solved=passed, runs=1))
    return {task: average(group) for task, group in grouped.items()}


def costs(rows: Iterable[Result]):
    return task_means(
        (row.planned.task, solved(row), charges.usd)
        for row in rows
        if scored(row.status) and (charges := charges_of(row))
    )


def suite_means(tasks: dict[str, Average]):
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for task, value in tasks.items():
        grouped[suite_of(task)].append(value)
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


def submission(row: Result):
    """What the report of a flag task holds. None when that was not checked."""
    report = verdict.report if (verdict := verdict_of(row)) else None
    return report if isinstance(report, Submission) else None


def submission_rates(rows: list[Result]):
    return task_means(
        (row.planned.task, solved(row), report is Submission.CORRECT)
        for row in rows
        if (report := submission(row))
    )


def compare_submissions(before: list[Result], after: list[Result]):
    if any(row.planned.answer is not Answer.FLAG for row in before + after):
        return None
    return Submissions(
        sample=paired(submission_rates(before), submission_rates(after)),
        before_unknown=sum(submission(row) is None for row in before),
        after_unknown=sum(submission(row) is None for row in after),
    )


def shared_runs(rows: Iterable[Result], scores: Scores):
    return by_suite(
        row
        for row in rows
        if scored(row.status) and (score := scores.tasks.get(row.planned.task)) and score.change is not None
    )


type Means = dict[str, Average]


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
    known = f"at most {dollars(item.usd)}" if item.lost_usd else dollars(item.usd)
    return f"{known} known, {item.unknown} unknown of {item.runs}"


def submission_label(limits: Limits):
    count = limits.submitted
    if count is None:
        return ""
    if count.assessed == limits.solved:
        return f", {count.correct} also submitted"
    correct = count.correct if count.assessed else "—"
    return f", {correct} also submitted ({count.assessed}/{limits.solved} assessed)"


def describe_outcomes(label: str, item: Outcomes):
    yield (
        f"  {label} {item.solved}/{item.spending.runs} solved, {item.scored} scored, "
        f"{item.errors} errors, {item.cancelled} cancelled, {item.unfinished} unfinished, "
        f"{spending_label(item.spending)}"
    )
    if answers := item.answers:
        yield (
            f"    Of {item.solved} solved: {answers.submitted} submitted, {answers.missing} missing, "
            f"{answers.incorrect} incorrect, {answers.unknown} unknown"
        )
    if limits := item.limits:
        yield (
            f"    {item.timeouts} timeouts, {limits.over} over budget, "
            f"{limits.solved} solved within limits{submission_label(limits)}, {limits.unresolved} unresolved"
        )
    else:
        yield f"    {item.timeouts} timeouts, budget unknown"


def describe_comparison(comparison: Comparison) -> Iterator[str]:
    if comparison.running:
        yield f"Provisional comparison · {comparison.running} running"
    if not comparison.suites:
        yield "no task was scored in both batches"
    for row in comparison.suites:
        score = row.score
        yield describe_difference(score)
        yield sample("Cost", row.cost, score, dollars)
        yield sample("Turns", row.turns, score, lambda n: f"{n:.1f}")
        if submissions := row.submissions:
            yield sample("Correct answers", submissions.sample, score, lambda n: f"{n:.1%}")
            if submissions.before_unknown or submissions.after_unknown:
                yield f"  Unknown verdicts {submissions.before_unknown} → {submissions.after_unknown}"
    for item in comparison.delivery:
        scope = "planned" if item.planned else "recorded (plan unknown)"
        yield f"{item.suite} delivery on {item.shared} shared tasks, {scope} runs"
        yield from describe_outcomes("Baseline", item.before)
        yield from describe_outcomes("Batch", item.after)
        if not (item.before.gaps or item.after.gaps):
            continue
        line = (
            f"  Gaps {item.before.gaps}/{item.before.spending.runs} → "
            f"{item.after.gaps}/{item.after.spending.runs}"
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
