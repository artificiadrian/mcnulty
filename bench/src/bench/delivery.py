"""Observed outcomes on shared tasks, including runs excluded from paired scores."""

from collections import Counter
from collections.abc import Iterable
from typing import Protocol

from pydantic import computed_field

from bench.results import Batch, Result, Snapshot, by_suite
from bench.suites.base import Answer, Model, Status


class Charged(Protocol):
    @property
    def usd(self) -> float | None: ...
    @property
    def lost_usd(self) -> float: ...


class Spending(Model):
    usd: float
    lost_usd: float
    """The part of `usd` that counts lost replies at their highest possible price."""
    unknown: int
    runs: int


def spending(rows: Iterable[Charged]):
    charged = list(rows)
    amounts = [row.usd for row in charged]
    nanos = 1_000_000_000
    return Spending(
        usd=sum(round(x * nanos) for x in amounts if x is not None) / nanos,
        lost_usd=sum(round(row.lost_usd * nanos) for row in charged) / nanos,
        unknown=amounts.count(None),
        runs=len(amounts),
    )


class Answers(Model):
    """Partition of solved flag runs. Older records may lack the answer file check."""

    submitted: int
    missing: int
    incorrect: int
    unknown: int


class SubmissionCount(Model):
    correct: int
    assessed: int


class Limits(Model):
    over: int
    solved: int
    unresolved: int
    submitted: SubmissionCount | None


class Outcomes(Model):
    spending: Spending
    solved: int
    scored: int
    errors: int
    cancelled: int
    unfinished: int
    timeouts: int
    answers: Answers | None
    limits: Limits | None

    @computed_field
    @property
    def gaps(self) -> int:
        return self.errors + self.cancelled + self.unfinished


class Bounds(Model):
    low: float
    high: float


class Delivery(Model):
    suite: str
    shared: int
    planned: bool
    before: Outcomes
    after: Outcomes

    @computed_field
    @property
    def bounds(self) -> Bounds | None:
        left, right = self.before, self.after
        if not self.planned or not (left.gaps or right.gaps):
            return None
        # A complete plan gives each task the same number of slots within a batch.
        a, b = left.spending.runs, right.spending.runs
        return Bounds(
            low=right.solved / b - (left.solved + left.gaps) / a,
            high=(right.solved + right.gaps) / b - left.solved / a,
        )


def answers(solved: list[Result]):
    submitted = sum(row.submitted is True for row in solved)
    missing = sum(row.submitted is False and row.answer_present is False for row in solved)
    incorrect = sum(row.submitted is False and row.answer_present is True for row in solved)
    return Answers(
        submitted=submitted,
        missing=missing,
        incorrect=incorrect,
        unknown=len(solved) - submitted - missing - incorrect,
    )


def over_budget(row: Result, settings: Batch | None):
    """None when unknown, also when only the highest price of lost replies puts the run over."""
    if settings is None or row.usd is None:
        return None
    limit = settings.cents / 100
    if row.usd <= limit:
        return False
    return True if row.usd - row.lost_usd > limit else None


def limits(rows: list[Result], solved: list[Result], settings: Batch, *, flags: bool):
    eligible = [row for row in solved if not row.timed_out and over_budget(row, settings) is not True]
    confirmed = [row for row in eligible if row.exit_code == 0 and over_budget(row, settings) is False]
    verdicts = [row.submitted for row in confirmed if row.submitted is not None]
    return Limits(
        over=sum(over_budget(row, settings) is True for row in rows),
        solved=len(confirmed),
        unresolved=len(eligible) - len(confirmed),
        submitted=SubmissionCount(correct=sum(verdicts), assessed=len(verdicts)) if flags else None,
    )


def outcomes(rows: list[Result], settings: Batch | None):
    counts = Counter(row.status for row in rows)
    solved = [row for row in rows if row.status == Status.PASS]
    flags = all(row.answer == Answer.FLAG for row in rows)
    return Outcomes(
        spending=spending(rows),
        solved=len(solved),
        scored=len(solved) + counts[Status.FAIL],
        errors=counts[Status.ERROR],
        cancelled=counts[Status.CANCELLED],
        unfinished=counts[Status.INCOMPLETE],
        timeouts=sum(row.timed_out for row in rows),
        answers=answers(solved) if flags else None,
        limits=limits(rows, solved, settings, flags=flags) if settings else None,
    )


def complete_plan(rows: list[Result], tasks: int, settings: Batch | None, answer: Answer):
    # Attempt IDs have already been checked for uniqueness and positivity.
    return (
        settings is not None
        and len(rows) == tasks * settings.repeat
        and all(
            row.attempt <= settings.repeat
            and row.has_grader is True
            and row.answer == answer
            and Status.UNGRADED not in (row.status, row.grade)
            for row in rows
        )
    )


def delivery(
    before: Snapshot, after: Snapshot, previous: Batch | None, current: Batch | None
) -> tuple[Delivery, ...]:
    if before.live or after.live:
        return ()
    old, new = by_suite(before.rows), by_suite(after.rows)
    changes: list[Delivery] = []
    for name in sorted(old.keys() & new.keys()):
        shared = {row.task for row in old[name]} & {row.task for row in new[name]}
        left = [row for row in old[name] if row.task in shared]
        right = [row for row in new[name] if row.task in shared]
        if not shared or all(row.has_grader is False for row in left + right):
            continue
        answer = left[0].answer
        changes.append(
            Delivery(
                suite=name,
                shared=len(shared),
                planned=complete_plan(left, len(shared), previous, answer)
                and complete_plan(right, len(shared), current, answer),
                before=outcomes(left, previous),
                after=outcomes(right, current),
            )
        )
    return tuple(changes)
