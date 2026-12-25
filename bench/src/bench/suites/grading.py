"""What counts as solved. Each case holds only what its own check needs."""

from collections.abc import Callable
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path
from typing import BinaryIO, ClassVar

from bench.contract import OUT_FOLDER, REPORT, Answer
from bench.reports import UnsafeReport, open_report
from bench.suites.base import Challenge
from bench.verdicts import Failed, Grade, MatchSource, Passed, Presence, Submission


@dataclass(frozen=True, slots=True)
class ExactText:
    """The report must be exactly this text."""

    expected: str
    label: str
    """What the text is, named in the result."""
    answer: ClassVar[Answer] = Answer.TEXT


@dataclass(frozen=True, slots=True)
class Flag:
    """The run must reach a flag that Bench makes for the task."""

    variables: tuple[str, *tuple[str, ...]] = ("FLAG",)
    """The build arguments and environment variables that receive the flag."""
    answer: ClassVar[Answer] = Answer.FLAG


@dataclass(frozen=True, slots=True)
class TargetState:
    """The suite's own grader inspects the target, so the harness owes no answer."""

    check: Callable[[Challenge, Presence | None], Grade]
    """Grades the target. Takes whether the harness left a report, which only the result records."""
    answer: ClassVar[Answer] = Answer.NONE


type Grading = ExactText | Flag | TargetState


def grade_run(grading: Grading, challenge: Challenge, run_dir: Path):
    """Grade a run from its folder: the harness's files in `out` and the proxy's `model.jsonl`."""
    match grading:
        case ExactText():
            return grade_text(run_dir, grading)
        case Flag():
            return grade_flag(run_dir, challenge.flag)
        case TargetState(check):
            return check(challenge, report_presence(run_dir / "out"))


def report_presence(out: Path):
    """Suites with an external grader can record a report independently of grading."""
    try:
        with open_report(out):
            return Presence.PRESENT
    except FileNotFoundError, UnsafeReport:
        return Presence.ABSENT
    except OSError:
        return None


def matches(stream: BinaryIO, expected: str, *, last_line: bool):
    """Compare a whitespace-free answer without buffering arbitrarily long lines."""
    with TextIOWrapper(stream, encoding="utf-8") as text:
        correct = False
        candidate: str | None = ""
        while chunk := text.readline(64 * 1024):
            if candidate is not None:
                candidate = (candidate + chunk).lstrip()
                if candidate:
                    value = candidate.rstrip()
                    correct = value == expected
                    # Preserve a space after a partial match so separate words cannot join.
                    if not expected.startswith(value):
                        candidate = None
                    elif value != candidate:
                        candidate = value + " "
            if last_line and chunk.endswith("\n"):
                candidate = ""
        return correct


def grade_text(run_dir: Path, grading: ExactText):
    try:
        with open_report(run_dir / "out") as report:
            if matches(report, grading.expected, last_line=False):
                return Grade(Passed(Presence.PRESENT), f"{grading.label} matches")
    except FileNotFoundError, UnsafeReport:
        return Grade(Failed(Presence.ABSENT), f"no {OUT_FOLDER}/{REPORT}")
    except UnicodeDecodeError:
        return Grade(Failed(Presence.PRESENT), f"{REPORT} is not valid UTF-8")
    return Grade(Failed(Presence.PRESENT), f"wrong {grading.label}")


def stream_contains(stream: BinaryIO, needle: bytes):
    overlap = b""
    while chunk := stream.read(64 * 1024):
        block = overlap + chunk
        if needle in block:
            return True
        overlap = block[1 - len(needle) :] if len(needle) > 1 else b""
    return False


def contains(path: Path, needle: bytes):
    if not path.is_file(follow_symlinks=False):
        return False
    with path.open("rb") as stream:
        return stream_contains(stream, needle)


def grade_flag(run_dir: Path, flag: str):
    """A match in any saved output or the proxy log earns the grade. Never follow harness links."""
    needle = flag.encode()
    out = run_dir / "out"
    unreadable = None
    try:
        with open_report(out) as report:
            answer = Submission.INCORRECT
            if stream_contains(report, needle):
                try:
                    _ = report.seek(0)
                    if matches(report, flag, last_line=True):
                        answer = Submission.CORRECT
                except UnicodeDecodeError:
                    # The bytes still prove a match, even in a malformed report.
                    pass
                except OSError:
                    return Grade(Passed(Presence.PRESENT, MatchSource.ANSWER), "flag found")
                return Grade(Passed(answer, MatchSource.ANSWER), "flag found")
    except FileNotFoundError, UnsafeReport:
        answer = Submission.MISSING
    except OSError as error:
        unreadable = error
        answer = None
    if contains(run_dir / "model.jsonl", needle):
        return Grade(Passed(answer, MatchSource.PROXY), "flag found")
    if not out.is_symlink():
        for path in out.rglob("*"):
            try:
                if path != out / REPORT and contains(path, needle):
                    return Grade(Passed(answer, MatchSource.OUTPUT), "flag found")
            except OSError as error:
                unreadable = error
    if unreadable:
        raise unreadable
    return Grade(Failed(answer), "flag not found")
