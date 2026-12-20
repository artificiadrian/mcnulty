"""Only the saved answer is part of the run detail. The output directory is untrusted."""

import os
from pathlib import Path
from stat import S_ISREG
from typing import Literal

from bench.results import Result, attempt_folder
from bench.suites.base import Answer, Model, Status

PREVIEW_BYTES = 16_384


class Preview(Model):
    text: str
    truncated: bool


type SavedAnswer = Preview | Literal["missing", "unavailable"] | None


def saved_answer(folder: Path, row: Result, *, live: bool) -> SavedAnswer:
    if row.answer == Answer.NONE or (live and row.status == Status.INCOMPLETE):
        return None
    try:
        path = attempt_folder(folder, row) / "out"
        directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # Open relative to the checked directory. A pipe must never block a dashboard worker.
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            file = os.open("answer.txt", flags, dir_fd=directory)
        finally:
            os.close(directory)
        try:
            info = os.fstat(file)
            if not S_ISREG(info.st_mode) or info.st_nlink != 1:
                return "unavailable"
            data = os.read(file, PREVIEW_BYTES + 1)
        finally:
            os.close(file)
    except FileNotFoundError:
        return "missing"
    except OSError, ValueError:
        return "unavailable"
    return Preview(
        text=data[:PREVIEW_BYTES].decode("utf-8", errors="replace"), truncated=len(data) > PREVIEW_BYTES
    )
