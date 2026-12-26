"""Search the calls you made before your context was shortened.

    history.find(r"/login|token")    # where a regular expression matches, oldest first
    history.call(12)                 # one call: .code, .output, .exit and .reasoning
    history.notes()                  # the notes you wrote each time

Everything is read from calls/ beside this file: 0012.py holds the code of call 12, 0012.out its full output,
0012.json its exit status and your reasoning before it, and 0012.notes.md the notes you wrote after it. A call
gets its .json when your context is next shortened, so recent calls have no .exit or .reasoning yet.
"""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
from typing import TextIO, cast, override

__all__ = ["call", "find", "notes"]
# Without it, help(history) opens with pages about the classes, and a reply cuts the functions.

CALLS = Path(__file__).resolve().parent / "calls"
SHOWN = 50
"""Entries a list shows. It holds all of them."""
BLOCK = 1024 * 1024
OVERLAP = 4096
"""Characters read again with the next block, so a match across the border is found."""
BEFORE, AFTER = 40, 80
"""Characters shown around the start of a match."""
END = 2000
"""Characters of code, reasoning and each end of the output that a call shows."""


class Found[Entry: (Match, Note)](list[Entry]):
    """A list that prints one entry after another."""

    @override
    def __repr__(self):
        lines = [repr(entry) for entry in self[:SHOWN]] or ["nothing found"]
        if rest := self[SHOWN:]:
            lines.append(f"… {len(rest)} more, from call {rest[0].number} on. Narrow the pattern.")
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class Match:
    """The matches in one text of a call."""

    number: int
    where: str
    """code, output, reasoning or notes"""
    text: str
    """The line around the first match, shortened."""
    count: int

    @override
    def __repr__(self):
        more = f" (+{self.count - 1} more)" if self.count > 1 else ""
        return f"call {self.number} {self.where}: {self.text}{more}"


@dataclass(frozen=True, slots=True)
class Note:
    """Notes from when the context was shortened after call `number`."""

    number: int
    text: str

    @override
    def __repr__(self):
        return f"--- notes after call {self.number}\n{self.text}"


@dataclass(frozen=True, slots=True)
class Call:
    number: int
    code: str
    exit: int | None
    """None when it is not saved."""
    reasoning: str
    """What you thought and wrote before the call. Empty when it is not saved or the provider kept it."""
    file: Path = field(repr=False)
    """The full output, which can be large."""

    @property
    def output(self):
        return read(self.file)

    @override
    def __repr__(self):
        return "\n".join(
            (
                f"--- call {self.number}, exit {'unknown' if self.exit is None else self.exit}",
                *(("--- reasoning", clipped(self.reasoning)) if self.reasoning else ()),
                "--- code",
                clipped(self.code),
                f"--- output, in full in {self.file}",
                ends(self.file),
            )
        )


def find(pattern: str, flags: int = 0) -> Found[Match]:
    """Where a regular expression matches in the code, full output, reasoning and notes of earlier calls,
    oldest first. Upper and lower case differ unless `flags` holds re.IGNORECASE.

    Each entry is one text that matches, with .number (the call), .where (code, output, reasoning or notes),
    .text (the first matching line, shortened) and .count (how many matches). Open it with call(number)."""
    wanted = re.compile(pattern, flags | re.MULTILINE)
    found = Found[Match]()
    # The newest call is the one that searches, and its code holds the pattern.
    for number in numbers()[:-1]:
        for where, stream in texts(number):
            with stream:
                if match := search(wanted, stream, number, where):
                    found.append(match)
    return found


def call(number: int) -> Call:
    """One call, with .code, .output, .exit and .reasoning. Printing it shows the start and end of a long
    output, and .output holds all of it."""
    known = numbers()
    if number not in known:
        held = f"calls {known[0]} to {known[-1]}" if known else "no calls"
        message = f"there is no call {number!r}; {CALLS} holds {held}"
        raise LookupError(message)
    status, reasoning = saved(number)
    return Call(number, read(path(number, "py")), status, reasoning, path(number, "out"))


def notes() -> Found[Note]:
    """The notes from each time your context was shortened, oldest first, with .number (the last call before)
    and .text."""
    files = ((number, path(number, "notes.md")) for number in numbers())
    return Found(Note(number, read(file)) for number, file in files if file.is_file())


def path(number: int, kind: str):
    return CALLS / f"{number:04d}.{kind}"


def numbers():
    return sorted(int(file.stem) for file in CALLS.glob("*.py") if file.stem.isdecimal())


def read(file: Path):
    """Empty for a file that is gone."""
    return file.read_text(encoding="utf-8", errors="replace") if file.is_file() else ""


def saved(number: int) -> tuple[int | None, str]:
    """The exit status and the reasoning."""
    try:
        row = cast("object", json.loads(read(path(number, "json"))))
    except ValueError:
        return None, ""
    if not isinstance(row, dict):
        return None, ""
    match cast("dict[str, object]", row):
        case {"exit": int(status), "reasoning": str(reasoning)}:
            return status, reasoning
        case _:
            return None, ""


def texts(number: int) -> Iterator[tuple[str, TextIO]]:
    yield "reasoning", StringIO(saved(number)[1])
    for where, kind in (("code", "py"), ("output", "out"), ("notes", "notes.md")):
        file = path(number, kind)
        if file.is_file():
            yield where, file.open(encoding="utf-8", errors="replace")


def search(wanted: re.Pattern[str], stream: TextIO, number: int, where: str):
    """Reads block by block, because an output can reach 1 GiB."""
    first, count = "", 0
    text, start = stream.read(BLOCK), 0
    while True:
        following = stream.read(BLOCK)
        # A match that starts near the end may go on in the next block, so it is left to that one.
        end = len(text) - OVERLAP if following else len(text) + 1
        done = end
        for match in wanted.finditer(text, start):
            if match.start() >= end:
                break
            first = first or around(text, match.start())
            count += 1
            done = max(done, match.end())
        if not following:
            return Match(number, where, first, count) if count else None
        # With what comes before, for ^ and \b and to show it.
        text, start = text[done - BEFORE :] + following, BEFORE


def around(text: str, start: int):
    """The part of the line around `start`, in printable characters."""
    before = text[max(0, start - BEFORE) : start].rpartition("\n")[2]
    after = text[start : start + AFTER].partition("\n")[0]
    shown = "".join(character if character.isprintable() else " " for character in before + after)
    return " ".join(shown.split()) or "(blank)"


def clipped(text: str):
    return text if len(text) <= END else f"{text[:END]}\n[… {len(text) - END} characters cut …]"


def ends(file: Path):
    """The start and end of a file, without reading the rest."""
    if not file.is_file():
        return "(not saved)"
    size = file.stat().st_size
    with file.open("rb") as stream:
        if size <= 2 * END:
            return stream.read().decode(errors="replace")
        head = stream.read(END).decode(errors="replace")
        _ = stream.seek(size - END)
        tail = stream.read().decode(errors="replace")
    return f"{head}\n[… {size - 2 * END} bytes cut …]\n{tail}"
