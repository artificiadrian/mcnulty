"""One attempt's result: a record per outcome, and the flat format of `result.json` and `summary.json`."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from sys import float_info
from typing import Annotated, ClassVar, Literal

from pydantic import Field, StrictBool, TypeAdapter

from bench.frozen import frozen
from bench.proxy.records import ProxyDiagnostics
from bench.reports import Presence
from bench.suites.base import (
    Answer,
    Failed,
    MatchSource,
    Model,
    NotGraded,
    Passed,
    Status,
    Submission,
    Verdict,
)

# The dashboard must be able to represent every saved count exactly.
type PositiveCount = Annotated[int, Field(strict=True, gt=0, le=2**53 - 1)]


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
    MALFORMED = "malformed"
    CANCELLED = "cancelled"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class Completed:
    """The harness exited with 0, so its agent reached an outcome."""

    exit_code: ClassVar[int] = 0


@dataclass(frozen=True, slots=True)
class TimedOut:
    """Bench's timeout stopped the harness. That is the agent's outcome too."""

    exit_code: ClassVar[None] = None


@dataclass(frozen=True, slots=True)
class Crashed:
    """The harness exited with another code, also when a cancellation stopped it."""

    exit_code: int


type Ending = Completed | TimedOut | Crashed


def read_ending(exit_code: int | None, *, timed_out: bool) -> Ending | None:
    if timed_out:
        return TimedOut()
    if exit_code is None:
        return None
    return Crashed(exit_code) if exit_code else Completed()


@dataclass(frozen=True, slots=True)
class Charges:
    """Model spending through the proxy at standard prices."""

    usd: float
    lost_usd: float = 0
    """The part of `usd` that counts lost replies at their highest possible price, so `usd` is at most."""


@dataclass(frozen=True, slots=True)
class Planned:
    """Which attempt this is and what it is graded on."""

    task: str
    answer: Answer
    has_grader: bool
    attempt: int
    image: str | None = None
    """The harness image's ID, which names the exact build. None when the build is unknown."""

    @property
    def id(self):
        return f"{self.task}/{self.attempt}"


@dataclass(frozen=True, slots=True, kw_only=True)
class Evidence:
    """What every started attempt leaves, whatever its outcome."""

    reason: str
    """What decided the status, used to group runs."""
    detail: str = ""
    """Whatever else happened."""
    seconds: float
    charges: Charges | None = None
    """None when the total is unknown."""
    proxy: ProxyDiagnostics | None = None
    stop_reason: StopReason | None = None
    """Harness self-report. Never used for grading or billing."""
    coverage: tuple[str, ...] = ()

    @property
    def summary(self):
        return "; ".join(filter(None, (self.reason, self.detail)))


@dataclass(frozen=True, slots=True)
class Unfinished:
    """No final result yet."""

    planned: Planned
    status: ClassVar[Literal[Status.INCOMPLETE]] = Status.INCOMPLETE


@dataclass(frozen=True, slots=True)
class Cancelled:
    planned: Planned
    evidence: Evidence
    ending: Ending | None
    """None when the harness never ran to an end."""
    status: ClassVar[Literal[Status.CANCELLED]] = Status.CANCELLED


@dataclass(frozen=True, slots=True)
class Errored:
    """Bench or the harness failed, so the attempt counts for no score."""

    planned: Planned
    evidence: Evidence
    ending: Ending | None
    """None when the harness never ran to an end."""
    verdict: Verdict | None = None
    """What the output of a crashed harness earned. None when grading never ran."""
    status: ClassVar[Literal[Status.ERROR]] = Status.ERROR


@dataclass(frozen=True, slots=True)
class Graded:
    planned: Planned
    evidence: Evidence
    ending: Completed | TimedOut
    verdict: Verdict

    @property
    def status(self):
        return self.verdict.status


type Result = Unfinished | Cancelled | Errored | Graded


def evidence_of(result: Result):
    return None if isinstance(result, Unfinished) else result.evidence


def charges_of(result: Result):
    return None if isinstance(result, Unfinished) else result.evidence.charges


def ending_of(result: Result):
    return None if isinstance(result, Unfinished) else result.ending


def verdict_of(result: Result):
    return result.verdict if isinstance(result, Graded | Errored) else None


def solved(result: Result):
    return isinstance(result, Graded) and isinstance(result.verdict, Passed)


class SavedAttempt(Model):
    """The file format: one flat object for every outcome."""

    task: str = Field(pattern=r"^[\w-][\w.-]*/[\w-][\w.-]*(/[\w-][\w.-]*)?$")
    answer: Answer
    has_grader: StrictBool
    attempt: PositiveCount
    status: Status
    grade: Literal[Status.PASS, Status.FAIL, Status.UNGRADED] | None = None
    match_source: MatchSource | None = None
    stop_reason: StopReason | None = None
    submitted: StrictBool | None = None
    answer_present: StrictBool | None = None
    reason: str = ""
    detail: str = ""
    seconds: float = Field(default=0, strict=True, ge=0, allow_inf_nan=False)
    exit_code: int | None = Field(default=None, strict=True, ge=0, le=255)
    # Spending totals convert each charge to nanodollars before summing.
    usd: float | None = Field(default=None, strict=True, ge=0, lt=float_info.max / 1e9)
    lost_usd: float = Field(default=0, strict=True, ge=0, allow_inf_nan=False)
    proxy: ProxyDiagnostics | None = None
    image: str | None = None
    coverage: tuple[str, ...] = ()
    timed_out: StrictBool = False

    @property
    def outcome(self):
        """The fields that can contradict each other."""
        return (
            self.status, self.grade, self.match_source, self.submitted, self.answer_present,
            self.exit_code, self.timed_out, self.usd, self.lost_usd,
        )  # fmt: skip


REPORTS: frozendict[tuple[bool | None, bool | None], Submission | Presence | None] = frozen(
    {
        (None, None): None,
        (None, True): Presence.PRESENT,
        (None, False): Presence.ABSENT,
        (False, False): Submission.MISSING,
        (False, True): Submission.INCORRECT,
        (True, True): Submission.CORRECT,
    }
)
"""The report's state by `submitted` and `answer_present`."""
REPORT_FIELDS = frozen({report: fields for fields, report in REPORTS.items()})


class ContradictionError(ValueError):
    """The saved fields describe no possible outcome."""


def read_verdict(saved: SavedAttempt) -> Verdict | None:
    report = REPORTS.get((saved.submitted, saved.answer_present))
    match saved.grade:
        case None:
            return None
        case Status.PASS:
            verdict = Passed(report, saved.match_source)
        case Status.FAIL if report is not Submission.CORRECT:
            verdict = Failed(report)
        case Status.UNGRADED if not isinstance(report, Submission):
            verdict = NotGraded(report)
        case _:
            message = "the report contradicts the grade"
            raise ContradictionError(message)
    if not saved.has_grader and not isinstance(verdict, NotGraded):
        message = "an ungraded suite cannot have a pass or fail verdict"
        raise ContradictionError(message)
    if saved.match_source and saved.answer is not Answer.FLAG:
        message = "only a flag has a match source"
        raise ContradictionError(message)
    if saved.match_source is MatchSource.ANSWER and not saved.answer_present:
        message = "a report match requires a saved report"
        raise ContradictionError(message)
    if saved.submitted and saved.match_source not in (None, MatchSource.ANSWER):
        message = "a submission must match in the report"
        raise ContradictionError(message)
    return verdict


def read_outcome(saved: SavedAttempt) -> Result:
    planned = Planned(saved.task, saved.answer, saved.has_grader, saved.attempt, saved.image)
    if saved.status is Status.INCOMPLETE:
        return Unfinished(planned)
    if saved.lost_usd > (saved.usd or 0):
        message = "lost replies cannot cost more than the total"
        raise ContradictionError(message)
    evidence = Evidence(
        reason=saved.reason,
        detail=saved.detail,
        seconds=saved.seconds,
        charges=None if saved.usd is None else Charges(saved.usd, saved.lost_usd),
        proxy=saved.proxy,
        stop_reason=saved.stop_reason,
        coverage=saved.coverage,
    )
    ending = read_ending(saved.exit_code, timed_out=saved.timed_out)
    if saved.status is Status.CANCELLED:
        return Cancelled(planned, evidence, ending)
    verdict = read_verdict(saved)
    if saved.status is Status.ERROR:
        return Errored(planned, evidence, ending, verdict)
    if verdict is None or not isinstance(ending, Completed | TimedOut):
        message = "a graded attempt needs a grade and a harness that reached an end"
        raise ContradictionError(message)
    return Graded(planned, evidence, ending, verdict)


def parse_result(saved: SavedAttempt) -> Result:
    result = read_outcome(saved)
    # Whatever the records cannot hold is a contradiction, such as a timeout with an exit code.
    if save_result(result).outcome != saved.outcome:
        message = f"fields contradict the status {saved.status}"
        raise ContradictionError(message)
    return result


def save_result(result: Result) -> SavedAttempt:
    planned = result.planned
    verdict = verdict_of(result)
    submitted, present = REPORT_FIELDS[verdict.report if verdict else None]
    evidence = evidence_of(result) or Evidence(reason="no final result yet", seconds=0)
    ending = ending_of(result)
    charges = evidence.charges
    return SavedAttempt(
        task=planned.task,
        answer=planned.answer,
        has_grader=planned.has_grader,
        attempt=planned.attempt,
        status=result.status,
        grade=verdict.status if verdict else None,
        match_source=verdict.source if isinstance(verdict, Passed) else None,
        stop_reason=evidence.stop_reason,
        submitted=submitted,
        answer_present=present,
        reason=evidence.reason,
        detail=evidence.detail,
        seconds=evidence.seconds,
        exit_code=ending.exit_code if ending else None,
        usd=charges.usd if charges else None,
        lost_usd=charges.lost_usd if charges else 0,
        proxy=evidence.proxy,
        image=planned.image,
        coverage=evidence.coverage,
        timed_out=isinstance(ending, TimedOut),
    )


def result_json(result: Result) -> dict[str, object]:
    return save_result(result).model_dump(mode="json")


def unique_attempts(results: Iterable[Result]):
    rows = tuple(results)
    if len({row.planned.id for row in rows}) != len(rows):
        message = "duplicate attempt in summary"
        raise ValueError(message)
    return rows


def read_result(data: bytes):
    """Parse a `result.json`. Raises ValueError for anything that is not a possible result."""
    return parse_result(SavedAttempt.model_validate_json(data))


SAVED_SUMMARY = TypeAdapter(tuple[SavedAttempt, ...])


def read_summary(data: bytes):
    """Parse a `summary.json`. Raises ValueError for anything that is not a possible batch."""
    return unique_attempts(parse_result(row) for row in SAVED_SUMMARY.validate_json(data))
