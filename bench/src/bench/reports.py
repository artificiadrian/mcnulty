"""Read a harness report from untrusted output without following links."""

import errno
import os
from contextlib import ExitStack, contextmanager
from enum import StrEnum
from io import TextIOWrapper
from pathlib import Path
from stat import S_ISREG
from typing import BinaryIO

REPORT = Path("workspace/report.md")


class UnsafeReport(OSError):
    """A link or special file cannot serve as the final report."""


class Presence(StrEnum):
    PRESENT = "present"
    ABSENT = "absent"


def report_presence(out: Path):
    """Suites with an external grader can record a report independently of grading."""
    try:
        with open_report(out):
            return Presence.PRESENT
    except FileNotFoundError, UnsafeReport:
        return Presence.ABSENT
    except OSError:
        return None


@contextmanager
def open_report(out: Path):
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        try:
            root = os.open(out, directory)
            _ = stack.callback(os.close, root)
            workspace = os.open(REPORT.parent, directory, dir_fd=root)
        except OSError as error:
            if error.errno in (errno.ELOOP, errno.ENOTDIR):
                raise UnsafeReport from error
            raise
        _ = stack.callback(os.close, workspace)
        # Reject devices before opening, then check the descriptor in case the entry changed.
        entry = os.stat(REPORT.name, dir_fd=workspace, follow_symlinks=False)
        if not S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise UnsafeReport
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(REPORT.name, flags, dir_fd=workspace)
        _ = stack.callback(os.close, fd)
        info = os.fstat(fd)
        if not os.path.samestat(entry, info) or info.st_nlink != 1:
            raise UnsafeReport
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream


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
