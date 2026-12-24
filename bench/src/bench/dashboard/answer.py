"""Only the saved answer is part of the run detail. The output directory is untrusted."""

from pathlib import Path
from typing import Literal

from bench.attempts import Result, Unfinished
from bench.reports import open_report
from bench.results import attempt_folder
from bench.suites.base import Model

PREVIEW_BYTES = 16_384


class Preview(Model):
    text: str
    truncated: bool


type SavedAnswer = Preview | Literal["missing", "unavailable"] | None


def saved_answer(folder: Path, row: Result, *, live: bool) -> SavedAnswer:
    if live and isinstance(row, Unfinished):
        return None
    try:
        with open_report(attempt_folder(folder, row.planned) / "out") as report:
            data = report.read(PREVIEW_BYTES + 1)
    except FileNotFoundError:
        return "missing"
    except OSError, ValueError:
        return "unavailable"
    return Preview(
        text=data[:PREVIEW_BYTES].decode("utf-8", errors="replace"), truncated=len(data) > PREVIEW_BYTES
    )
