"""Observed outcomes on shared tasks, including runs excluded from paired scores."""

from collections import Counter
from collections.abc import Iterable
from math import fsum

from pydantic import computed_field

from bench.analysis.scores import by_suite
from bench.contract import Answer
from bench.records import Record
from bench.reports import Presence
from bench.saved.attempts import (
    Charges,
    Completed,
    Graded,
    Result,
    TimedOut,
    charges_of,
    ending_of,
    solved,
    verdict_of,
)
from bench.saved.batches import Batch, Snapshot
from bench.verdicts import NotGraded, Status, Submission


class Spending(Record):
    usd: float
    lost_usd: float
    """The part of `usd` that counts lost replies at their highest possible price."""
    unknown: int
    runs: int


def spending(rows: Iterable[Result]):
    charges = [charges_of(row) for row in rows]
    known = [item for item in charges if item is not None]
    return Spending(
        usd=fsum(item.usd for item in known),
        lost_usd=fsum(item.lost_usd for item in known),
        unknown=len(charges) - len(known),
        runs=len(charges),
    )


class Answers(Record):
    """Partition of solved flag runs. Older records may lack the answer file check."""

    submitted: int
    missing: int
    incorrect: int
    unknown: int


class SubmissionCount(Record):
    correct: int
    assessed: int


class Limits(Record):
    over: int
    solved: int
    unresolved: int
    submitted: SubmissionCount | None


class Outcomes(Record):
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


class Bounds(Record):
    low: float
    high: float


class Delivery(Record):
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


def answers(reports: Iterable[Submission | Presence | None]):
    counts = Counter(reports)
    submitted, missing, incorrect = (
        counts[kind] for kind in (Submission.CORRECT, Submission.MISSING, Submission.INCORRECT)
    )
    return Answers(
        submitted=submitted,
        missing=missing,
        incorrect=incorrect,
        unknown=counts.total() - submitted - missing - incorrect,
    )


def over_budget(charges: Charges | None, settings: Batch | None):
    """None when unknown, also when only the highest price of lost replies puts the run over."""
    if settings is None or charges is None:
        return None
    limit = settings.cents / 100
    if charges.usd <= limit:
        return False
    return True if charges.usd - charges.lost_usd > limit else None


def limits(rows: Iterable[Result], passed: Iterable[Graded], settings: Batch, *, flags: bool):
    in_time = [
        (row, over_budget(row.evidence.charges, settings))
        for row in passed
        if isinstance(row.ending, Completed)
    ]
    confirmed = [row.verdict.report for row, over in in_time if over is False]
    verdicts = [report for report in confirmed if isinstance(report, Submission)]
    return Limits(
        over=sum(over_budget(charges_of(row), settings) is True for row in rows),
        solved=len(confirmed),
        unresolved=sum(over is None for _, over in in_time),
        submitted=SubmissionCount(correct=verdicts.count(Submission.CORRECT), assessed=len(verdicts))
        if flags
        else None,
    )


def outcomes(rows: list[Result], settings: Batch | None):
    counts = Counter(row.status for row in rows)
    passed = [row for row in rows if isinstance(row, Graded) and solved(row)]
    flags = all(row.planned.answer is Answer.FLAG for row in rows)
    return Outcomes(
        spending=spending(rows),
        solved=len(passed),
        scored=len(passed) + counts[Status.FAIL],
        errors=counts[Status.ERROR],
        cancelled=counts[Status.CANCELLED],
        unfinished=counts[Status.INCOMPLETE],
        timeouts=sum(isinstance(ending_of(row), TimedOut) for row in rows),
        answers=answers(row.verdict.report for row in passed) if flags else None,
        limits=limits(rows, passed, settings, flags=flags) if settings else None,
    )


def complete_plan(rows: list[Result], tasks: int, settings: Batch | None, answer: Answer):
    # Attempt IDs have already been checked for uniqueness and positivity.
    return (
        settings is not None
        and len(rows) == tasks * settings.repeat
        and all(
            row.planned.attempt <= settings.repeat
            and row.planned.has_grader
            and row.planned.answer is answer
            and not isinstance(verdict_of(row), NotGraded)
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
        shared = {row.planned.task for row in old[name]} & {row.planned.task for row in new[name]}
        left = [row for row in old[name] if row.planned.task in shared]
        right = [row for row in new[name] if row.planned.task in shared]
        if not shared or not any(row.planned.has_grader for row in left + right):
            continue
        answer = left[0].planned.answer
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
