"""A run as a row of its batch."""

from collections.abc import Iterable
from enum import StrEnum

from bench.attempts import Result, charges_of, save_result
from bench.comparison import (
    task_means,
)
from bench.dashboard.digest import Digest, RunFacts
from bench.delivery import over_budget
from bench.proxy.records import ProxyDiagnostics
from bench.results import (
    Batch,
    scored,
)
from bench.suites.base import Answer, Model, Status


class Progress(StrEnum):
    """An unfinished run of a live batch."""

    RUNNING = "running"
    WAITING = "waiting"


type Shown = Status | Progress


class RunRow(Model):
    facts: Digest
    task: str
    attempt: int
    status: Shown
    reason: str
    detail: str
    seconds: float
    usd: float | None
    lost_usd: float
    grade: Status | None
    submitted: bool | None
    answer_present: bool | None
    has_flag: bool
    timed_out: bool
    over_budget: bool | None
    proxy: ProxyDiagnostics | None


def describe_run(result: Result, seen: RunFacts, *, live: bool, settings: Batch | None = None):
    saved = save_result(result)
    facts = seen.digest
    if saved.coverage:
        facts = facts.model_copy(update={"coverage": facts.coverage + saved.coverage})
    status: Shown = saved.status
    if status is Status.INCOMPLETE and live:
        # One run at a time has started without a saved result.
        status = Progress.RUNNING if facts.started else Progress.WAITING
    counted = status is Progress.RUNNING and not facts.coverage and not seen.uncertain
    unfinished = isinstance(status, Progress)
    return RunRow(
        facts=facts,
        task=saved.task,
        attempt=saved.attempt,
        status=status,
        reason="" if unfinished else saved.reason,
        detail="" if unfinished else saved.detail,
        seconds=saved.seconds,
        usd=facts.spent if counted else saved.usd,
        lost_usd=seen.lost if counted or saved.usd is None else saved.lost_usd,
        grade=saved.grade,
        submitted=saved.submitted,
        answer_present=saved.answer_present,
        has_flag=saved.answer is Answer.FLAG,
        timed_out=saved.timed_out,
        proxy=saved.proxy,
        over_budget=over_budget(charges_of(result), settings),
    )


def comparable(run: RunRow):
    """Whether a scored run's cost and turns are both known."""
    known = run.usd is not None and run.facts.started and not run.facts.coverage
    return scored(run.status) and known


def turn_counts(runs: Iterable[RunRow]):
    return task_means(
        (row.task, row.status is Status.PASS, row.facts.turns) for row in runs if comparable(row)
    )
