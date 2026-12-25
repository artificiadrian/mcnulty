"""What a run earned."""

from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar, Literal

from bench.reports import Presence


class Status(StrEnum):
    PASS = "pass"  # noqa: S105 - a run status, not a password
    FAIL = "fail"
    ERROR = "error"
    UNGRADED = "ungraded"
    INCOMPLETE = "incomplete"
    CANCELLED = "cancelled"


class MatchSource(StrEnum):
    ANSWER = "answer"
    PROXY = "proxy"
    OUTPUT = "output"


class Submission(StrEnum):
    MISSING = "missing"
    INCORRECT = "incorrect"
    CORRECT = "correct"


@dataclass(frozen=True, slots=True)
class Passed:
    report: Submission | Presence | None = None
    """What the harness's final report holds. None when it could not be checked."""
    source: MatchSource | None = None
    """First matching source of a flag in grading order, independent of discovery time."""
    status: ClassVar[Literal[Status.PASS]] = Status.PASS


@dataclass(frozen=True, slots=True)
class Failed:
    report: Literal[Submission.MISSING, Submission.INCORRECT] | Presence | None = None
    status: ClassVar[Literal[Status.FAIL]] = Status.FAIL


@dataclass(frozen=True, slots=True)
class NotGraded:
    """The output is saved for grading outside Bench."""

    report: Presence | None = None
    status: ClassVar[Literal[Status.UNGRADED]] = Status.UNGRADED


type Verdict = Passed | Failed | NotGraded


@dataclass(frozen=True, slots=True)
class Grade:
    """What the output earned, also when the harness failed."""

    verdict: Verdict
    detail: str
