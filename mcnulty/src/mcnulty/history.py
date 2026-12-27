"""Look up the calls you made before your context was shortened.

    history.call(12)                       # one call, shortened; .output, .code and .reasoning hold all
    history.find("token", calls=[12, 14])  # every match of a regular expression in these calls
    history.find("login|token")            # which calls match, oldest first
    history.notes()                        # the notes you wrote each time

Wherever a call is expected, pass its number, anything that call, find or notes returned, or a list of these.
So history.find("token", calls=history.find("login")) searches only the calls that match "login".

Everything is read from calls/ beside this file: 0012.py holds the code of call 12, 0012.out its full output,
0012.json its exit status and your reasoning before it, and 0012.notes.md the notes you wrote after it. A call
gets its .json when your context is next shortened, so recent calls have no .returncode or .reasoning yet.
"""

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
from typing import SupportsIndex, TextIO, cast, overload, override

__all__ = ["call", "find", "notes"]
# Without it, help(history) opens with pages about the classes, and a reply cuts the functions.

CALLS = Path(__file__).resolve().parent / "calls"
SHOWN_BYTES = 4500
"""What one call shows, so that it takes about half a reply."""
LIST_BYTES = 6000
"""What a list shows. It holds all its entries."""
LEAST = 300
"""What an entry of a long list shows at least."""
NAMED = 10
"""How many calls a remark names."""
BLOCK = 1024 * 1024
OVERLAP = 4096
"""Characters read again with the next block, so a match across the border is found."""


@dataclass(frozen=True, slots=True)
class _View:
    """How a search shows what it finds in one text."""

    before: int
    after: int
    """Characters around the start of a match."""
    matches: int
    """How many matches get an entry. The last one counts the rest."""


OVERVIEW = _View(before=40, after=80, matches=1)
"""For a search through all calls."""
CLOSE = _View(before=100, after=200, matches=20)
"""For a search in chosen calls, where the matches themselves are wanted."""


class Found[Entry: (Match, Note, Call)](list[Entry]):
    """A list that prints its entries one after another, shortened to fit in a reply."""

    def __init__(self, entries: Iterable[Entry] = (), remark: str = ""):
        super().__init__(entries)
        self.remark: str = remark

    @overload
    def __getitem__(self, index: SupportsIndex) -> Entry: ...
    @overload
    def __getitem__(self, index: slice) -> Found[Entry]: ...
    @override
    def __getitem__(self, index: SupportsIndex | slice) -> Entry | Found[Entry]:
        if isinstance(index, slice):
            return Found(super().__getitem__(index), self.remark)
        return super().__getitem__(index)

    @override
    def __repr__(self):
        share = max(LEAST, LIST_BYTES // max(len(self), 1))
        lines = [f"[{self.remark}]"] if self.remark else []
        size = 0
        for position, entry in enumerate(self):
            text = entry.shown(min(share, SHOWN_BYTES))
            size += _size(text)
            if position and size > LIST_BYTES:
                left = f"… {len(self) - position} more, from call {entry.number} on."
                lines.append(f"{left} Narrow the search or show a slice such as [{position}:].")
                break
            lines.append(text)
        return "\n".join(lines if self else [*lines, "nothing found"])


@dataclass(frozen=True, slots=True)
class Match:
    """A match in one text of a call."""

    number: int
    where: str
    """code, output, reasoning or notes"""
    text: str
    """The line around the match, shortened."""
    count: int
    """This match and those after it in the same text that have no entry of their own."""

    def shown(self, _limit: int):
        more = f" (+{self.count - 1} more)" if self.count > 1 else ""
        return f"call {self.number} {self.where}: {self.text}{more}"

    @override
    def __repr__(self):
        return self.shown(SHOWN_BYTES)


@dataclass(frozen=True, slots=True)
class Note:
    """Notes from when the context was shortened after call `number`."""

    number: int
    text: str

    def shown(self, limit: int):
        return f"--- notes after call {self.number}\n{_clipped(self.text, limit)}"

    @override
    def __repr__(self):
        return f"--- notes after call {self.number}\n{self.text}"


@dataclass(frozen=True, slots=True)
class Call:
    number: int
    code: str
    returncode: int | None
    """The exit status. None when it is not saved."""
    reasoning: str
    """What you thought and wrote before the call. Empty when it is not saved or the provider kept it."""
    file: Path = field(repr=False)
    """The full output, which can be large."""
    whole: bool = field(default=True, repr=False)
    """Whether all of the output was saved."""

    @property
    def output(self):
        if not self.file.is_file():
            message = f"the output of call {self.number} is not saved: {self.file} is gone"
            raise FileNotFoundError(message)
        return _read(self.file)

    @property
    def exit(self):
        return self.returncode

    def shown(self, limit: int):
        """The output gets the room that the reasoning and the code leave."""
        reasoning = _clipped(self.reasoning, limit // 10)
        code = _clipped(self.code, limit // 2)
        rest = limit - min(_size(reasoning), limit // 10) - min(_size(code), limit // 2)
        return "\n".join(
            (
                f"--- call {self.number}, exit {'unknown' if self.returncode is None else self.returncode}",
                *(("--- reasoning", reasoning) if reasoning else ()),
                "--- code",
                code,
                f"--- output, {'in full' if self.whole else 'saved only in part'} in {self.file}",
                _ends(self.file, rest // 2),
            )
        )

    @override
    def __repr__(self):
        return self.shown(SHOWN_BYTES)


type One = int | str | Match | Call | Note
"""A call: its number, also as text, or something that names one."""
type Calls = One | Iterable[Calls]
"""One call or several, nested in any way."""


def find(
    pattern: str | re.Pattern[str],
    calls: Calls | None = None,
    *more: Calls,
    flags: int | None = None,
) -> Found[Match]:
    """Where a regular expression matches in the code, full output, reasoning and notes of earlier calls,
    oldest first. Case is ignored unless you pass flags=0 or a compiled pattern, which keeps its own flags.

    Without `calls` it searches all calls and gives one entry for each text that matches. With `calls`, such
    as calls=12 or calls=[12, 14], it gives an entry for each match, with more of the text around it.

    An entry has .number (the call), .where (code, output, reasoning or notes), .text and .count (this match
    and those after it without an entry). Open its call with call(entry)."""
    scope: list[Calls] = []
    added = 0
    for part in (calls, *more):
        # A flag is a number too, so find("x", re.I) would search call 2.
        if isinstance(part, re.RegexFlag):
            added |= part
        elif part is not None:
            scope.append(part)
    if flags is None:
        flags = 0 if isinstance(pattern, re.Pattern) else re.IGNORECASE
    wanted, remark = _compiled(pattern, flags | added)
    # The newest call is the one that searches, and its code holds the pattern.
    searched, view = (_existing(scope), CLOSE) if scope else (_numbers()[:-1], OVERVIEW)
    found = Found[Match](remark="; ".join(part for part in (remark, _unsearched(searched)) if part))
    for number in searched:
        for where, stream in _texts(number):
            with stream:
                found.extend(_search(wanted, stream, number, where, view))
    return found


@overload
def call(calls: One) -> Call: ...
@overload
def call(calls: Iterable[Calls]) -> Found[Call]: ...
@overload
def call(calls: Calls, second: Calls, /, *more: Calls) -> Found[Call]: ...
def call(calls: Calls, *more: Calls) -> Call | Found[Call]:
    """One call, such as call(12), or a list of them for call([12, 14]). It prints shortened: the start of
    the code, and the start and end of the output. .code, .output and .reasoning hold all of it, and
    .returncode is the exit status."""
    opened = Found(map(_load, _existing((calls, more))))
    return opened[0] if not more and isinstance(calls, int | str | Match | Call | Note) else opened


def notes() -> Found[Note]:
    """The notes from each time your context was shortened, oldest first, with .number (the last call before)
    and .text."""
    files = ((number, _path(number, "notes.md")) for number in _numbers())
    return Found(Note(number, _read(file)) for number, file in files if file.is_file())


def _chosen(calls: Calls) -> Iterator[int]:
    """The numbers of the calls that the model named in one of many ways."""
    match calls:
        case int():
            yield calls
        # Before the lists, because a string holds strings without end.
        case str() if calls.strip().isdecimal():
            yield int(calls)
        case Match() | Call() | Note():
            yield calls.number
        # Bytes are a list of numbers, but never meant as one.
        case Iterable() if not isinstance(calls, str | bytes):
            for part in calls:
                yield from _chosen(part)
        case _:
            message = f"{calls!r} is no call; pass a number, a result of find or call, or a list of these"
            raise TypeError(message)


def _existing(calls: Calls):
    known = _numbers()
    wanted = sorted(set(_chosen(calls)))
    if missing := [number for number in wanted if number not in known]:
        held = f"calls {known[0]} to {known[-1]}" if known else "no calls"
        message = f"there is no call {', '.join(map(str, missing))}; {CALLS} holds {held}"
        raise LookupError(message)
    return wanted


def _load(number: int):
    saved = _saved(number)
    code = _read(_path(number, "py"))
    return Call(number, code, saved.returncode, saved.reasoning, _path(number, "out"), saved.whole)


def _unsearched(numbers: list[int]):
    """Which outputs a search cannot see, because a match may be missing for that reason alone."""
    gone = [number for number in numbers if not _path(number, "out").is_file()]
    part = [number for number in numbers if number not in gone and not _saved(number).whole]
    return "; ".join(
        f"{problem}: {', '.join(map(str, calls[:NAMED]))}"
        + (f" and {len(calls) - NAMED} more" if len(calls) > NAMED else "")
        for problem, calls in (
            ("not searched, because their output is gone, calls", gone),
            ("searched only in part, because the rest was not saved, calls", part),
        )
        if calls
    )


def _compiled(pattern: str | re.Pattern[str], flags: int):
    """The pattern, and a remark when it was no regular expression and is searched as plain text."""
    if isinstance(pattern, re.Pattern):
        return re.compile(pattern.pattern, pattern.flags | flags | re.MULTILINE), ""
    try:
        return re.compile(pattern, flags | re.MULTILINE), ""
    except re.PatternError as error:
        remark = f"not a regular expression ({error}), so searched as plain text"
        return re.compile(re.escape(pattern), flags | re.MULTILINE), remark


def _path(number: int, kind: str):
    return CALLS / f"{number:04d}.{kind}"


def _numbers():
    return sorted(int(file.stem) for file in CALLS.glob("*.py") if file.stem.isdecimal())


def _read(file: Path):
    """Empty for a file that is gone."""
    return file.read_text(encoding="utf-8", errors="replace") if file.is_file() else ""


@dataclass(frozen=True, slots=True)
class _Saved:
    """What a call's .json holds."""

    returncode: int | None = None
    reasoning: str = ""
    whole: bool = True
    """False when McNulty knows that the output file is incomplete."""


def _saved(number: int):
    try:
        row = cast("object", json.loads(_read(_path(number, "json"))))
    except ValueError:
        return _Saved()
    if not isinstance(row, dict):
        return _Saved()
    match cast("dict[str, object]", row):
        case {"exit": int(status), "reasoning": str(reasoning), "whole": bool(whole)}:
            return _Saved(status, reasoning, whole)
        case _:
            return _Saved()


def _texts(number: int) -> Iterator[tuple[str, TextIO]]:
    yield "reasoning", StringIO(_saved(number).reasoning)
    for where, kind in (("code", "py"), ("output", "out"), ("notes", "notes.md")):
        file = _path(number, kind)
        if file.is_file():
            yield where, file.open(encoding="utf-8", errors="replace")


def _search(wanted: re.Pattern[str], stream: TextIO, number: int, where: str, view: _View):
    """Reads block by block, because an output can reach 1 GiB."""
    shown: list[str] = []
    count = 0
    text, start = stream.read(BLOCK), 0
    while True:
        following = stream.read(BLOCK)
        # A match that starts near the end may go on in the next block, so it is left to that one.
        end = len(text) - OVERLAP if following else len(text) + 1
        done = end
        for match in wanted.finditer(text, start):
            if match.start() >= end:
                break
            if len(shown) < view.matches:
                shown.append(_around(text, match.start(), view))
            count += 1
            done = max(done, match.end())
        if not following:
            break
        # With what comes before, for ^ and \b and to show it.
        text, start = text[done - view.before :] + following, view.before
    last = len(shown) - 1
    return [
        Match(number, where, line, count - last if index == last else 1) for index, line in enumerate(shown)
    ]


def _around(text: str, start: int, view: _View):
    """The part of the line around `start`, in printable characters."""
    before = text[max(0, start - view.before) : start].rpartition("\n")[2]
    after = text[start : start + view.after].partition("\n")[0]
    shown = "".join(character if character.isprintable() else " " for character in before + after)
    return " ".join(shown.split()) or "(blank)"


def _size(text: str):
    # Saved reasoning can hold a lone surrogate, which has no UTF-8 form.
    return len(text.encode("utf-8", "replace"))


def _clipped(text: str, limit: int):
    data = text.encode("utf-8", "replace")
    if len(data) <= limit:
        return text
    return f"{data[:limit].decode(errors='ignore')}\n[… {len(data) - limit} bytes cut …]"


def _ends(file: Path, half: int) -> str:
    """The first and last `half` bytes of a file, without reading the rest."""
    if not file.is_file():
        return "(not saved)"
    size = file.stat().st_size
    with file.open("rb") as stream:
        if size <= 2 * half:
            text = stream.read().decode(errors="replace")
        else:
            head = stream.read(half).decode(errors="replace")
            _ = stream.seek(size - half)
            tail = stream.read(half).decode(errors="replace")
            text = f"{head}\n[… {size - 2 * half} bytes cut …]\n{tail}"
    # A byte that is not UTF-8 takes three once it is replaced.
    return text if _size(text) <= 2 * half + LEAST else _ends(file, half // 3)
