"""Saves what a shortened conversation drops, and the module `history` with which the model searches it."""

import json
import os
import secrets
from collections.abc import Generator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path

from mcnulty.kernel.capture import call_file
from mcnulty.notebook import Cell

SOURCE = Path(__file__).with_name("history.py").read_bytes()
"""The model gets a copy, because it runs on the machine's Python and may read and change it."""
TITLE = SOURCE.partition(b"\n")[0]


@contextmanager
def written(path: Path, data: bytes) -> Generator[Path]:
    """A temporary file beside `path` that holds `data`. Model code may have put a pipe or a link at `path`,
    and opening that could block or write elsewhere."""
    path.parent.mkdir(exist_ok=True)
    temporary = path.with_name(f".{path.name}-{secrets.token_hex(16)}")
    try:
        _ = temporary.write_bytes(data)
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def save(path: Path, data: bytes):
    # A full disk or a folder at the path loses the file, not the run.
    with suppress(OSError), written(path, data) as temporary:
        _ = temporary.replace(path)


def installed(path: Path):
    """Whether `path` holds the module, perhaps changed by the model, and not a file of the model's own."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
            return stream.read(len(TITLE)) == TITLE
    except OSError:
        return False


def notes_file(workspace: Path, number: int):
    """Where the notes written after call `number` are."""
    return call_file(workspace, number).with_suffix(".notes.md")


def keep(workspace: Path, cells: Sequence[Cell], notes: str):
    """Save the calls' reasoning and the notes. Returns whether the model can import `history`."""
    for cell in cells:
        row = {"exit": cell.exit_code, "reasoning": cell.reasoning, "whole": cell.whole}
        save(call_file(workspace, cell.number).with_suffix(".json"), json.dumps(row).encode())
    if cells:
        save(notes_file(workspace, cells[-1].number), notes.encode("utf-8", "replace"))
    module = workspace / "history.py"
    # Linking fails when the name is taken.
    with suppress(OSError), written(module, SOURCE) as temporary:
        module.hardlink_to(temporary)
    return installed(module)
