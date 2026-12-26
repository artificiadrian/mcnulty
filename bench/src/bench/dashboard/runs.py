"""A run as a row of its batch."""

from enum import StrEnum
from typing import Literal

from bench.analysis.delivery import over_budget
from bench.analysis.digest import Digest, RunFacts, StopCause
from bench.contract import Answer, StopReason
from bench.proxy.records import ProxyDiagnostics
from bench.records import Record
from bench.saved.attempts import Result, charges_of, save_result, submission_of
from bench.saved.batches import Batch
from bench.verdicts import Status, Submission


class Progress(StrEnum):
    """An unfinished run of a live batch."""

    RUNNING = "running"
    WAITING = "waiting"


type Shown = Status | Progress


class RunRow(Record):
    facts: Digest
    task: str
    attempt: int
    status: Shown
    reason: str
    detail: str
    stop_reason: StopReason | None
    """Why the harness says it stopped. None when it did not say."""
    seconds: float
    usd: float | None
    lost_usd: float
    grade: Literal[Status.PASS, Status.FAIL] | None
    submission: Submission | None
    has_flag: bool
    timed_out: bool
    over_budget: bool | None
    proxy: ProxyDiagnostics | None


def shown_status(result: Result, seen: RunFacts, *, live: bool) -> Shown:
    if live and result.status is Status.INCOMPLETE:
        # One run at a time has started without a saved result.
        return Progress.RUNNING if seen.digest.started else Progress.WAITING
    return result.status


def describe_run(result: Result, seen: RunFacts, *, live: bool, settings: Batch | None = None):
    saved = save_result(result)
    facts = seen.digest
    status = shown_status(result, seen, live=live)
    counted = status is Progress.RUNNING and not facts.coverage and not seen.uncertain
    unfinished = isinstance(status, Progress)
    return RunRow(
        facts=facts,
        task=saved.task,
        attempt=saved.attempt,
        status=status,
        reason="" if unfinished else saved.reason,
        detail="" if unfinished else saved.detail,
        stop_reason=saved.stop_reason,
        seconds=saved.seconds,
        usd=facts.spent if counted else saved.usd,
        lost_usd=seen.lost if counted or saved.usd is None else saved.lost_usd,
        grade=saved.grade,
        submission=submission_of(result),
        has_flag=saved.answer is Answer.FLAG,
        # A run killed before its result was saved has its end only in the timeline.
        timed_out=saved.timed_out or facts.ending is StopCause.TIME,
        proxy=saved.proxy,
        over_budget=over_budget(charges_of(result), settings),
    )
