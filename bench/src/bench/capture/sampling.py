"""Puts a run's similar web exchanges into groups, and chooses which bodies to save: samples of each group."""

import html
import json
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from hashlib import blake2b
from typing import NamedTuple, final
from urllib.parse import unquote_plus

from pydantic import JsonValue, TypeAdapter, ValidationError

from bench.capture.events import Omission

# How many exchanges of a group keep their bodies.
SAMPLES = 5
# Once this many paths of a turn gave the same answer, its other paths share one group, as in a scan for
# pages.
SAME_ANSWER_PATHS = 20
# Bytes of body text saved per run. Each turn gets a tenth of what is left, within the two bounds below. The
# lower one holds even once the run's bytes are gone, so a late turn still saves something.
RUN_BYTES = 100_000_000
MOST_PER_TURN = 8_000_000
LEAST_PER_TURN = 250_000
# How many kinds of answer, such as another status, keep their first exchanges in a turn even beyond its
# limits.
MAX_KINDS = 50
# How many groups a turn tells apart, which bounds the memory of a scan whose answers all differ.
MAX_GROUPS = 20_000
# Only this much of an answer is compared. The size of a longer one must match too.
COMPARED_CHARACTERS = 64_000
# How many sent values are looked for in an answer, the longest first.
MAX_VALUES = 32
# Shorter values turn up in an answer by chance.
VALUE_CHARACTERS = 3

# What varies between similar texts always holds a digit. The target writes these texts, so no pattern may
# backtrack: each match starts only where its run of characters starts.
RUN = re.compile(r"(?<![\w+/-])[A-Za-z_+/-]*+\d[\w+/-]*+=*+", re.ASCII)
# A long run with both cases and a digit before a letter, which names lack: base64 and most tokens.
TOKEN = re.compile(r"(?=.*?\d[A-Za-z])(?=.*?[A-Z])(?=.*?[a-z]).{20,}")
# Within a run: a UUID, or a word with a letter and a digit, such as a hash.
WORD = re.compile(
    r"\b[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\b|\b(?!\d++\b)(?=[^\W\d]*+\d)\w{6,}+", re.ASCII
)
# A date, a time, an address, a decimal or a number of several digits. A lone digit stays, because it can be
# the answer, as in {"ok":1}.
NUMBER = re.compile(r"\d(?:\d|[.,:/-]\d)++", re.ASCII)
MARK = "#"
# Longer parts are not cached, which bounds the cache's memory.
CACHED_CHARACTERS = 1000


def outline_run(match: re.Match[str]):
    run = match[0]
    return MARK if TOKEN.fullmatch(run) else WORD.sub(MARK, run)


def outline_part(text: str):
    return NUMBER.sub(MARK, RUN.sub(outline_run, text))


outline_short = lru_cache(maxsize=2048)(outline_part)


def outline(text: str):
    """The text with everything that usually varies replaced by a mark."""
    # Pages repeat most of their lines or tags, so the cache spares most of the work. Nothing that varies
    # spans a separator.
    separator = next((mark for mark in "\n<" if mark in text), '"')
    return separator.join(
        [
            outline_short(part) if len(part) <= CACHED_CHARACTERS else outline_part(part)
            for part in text.split(separator)
        ]
    )


JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)


def iter_strings(value: JsonValue) -> Iterator[str]:
    match value:
        case str():
            yield value
        case list():
            for item in value:
                yield from iter_strings(item)
        case dict():
            for item in value.values():
                yield from iter_strings(item)
        case _:
            pass


def iter_form_values(text: str):
    """The values of a query or a form, as sent and decoded."""
    for pair in text.split("&"):
        value = pair.partition("=")[2]
        yield value
        yield unquote_plus(value)


def iter_body_values(body: str) -> Iterator[str]:
    if body.startswith(("{", "[")):
        try:
            yield from iter_strings(JSON.validate_json(body))
        except ValidationError:
            # The start of a long body.
            yield from body.split('"')
        return
    yield from iter_form_values(body)
    # The lines of plain text or an upload, and the texts between tags.
    yield from re.split(r"[<>\r\n]+", body)


def iter_escaped(value: str) -> Iterator[str]:
    """The forms in which HTML and JSON repeat a value. HTML has several for a single quote."""
    escaped = html.escape(value)
    yield from (escaped, escaped.replace("&#x27;", "&#39;"), escaped.replace("&#x27;", "&#039;"))
    yield html.escape(value, quote=False)
    yield json.dumps(value)[1:-1]


def sent_values(url: str, body: str):
    """What an answer may repeat of its request, the longest first."""
    path, _, query = url.partition("?")
    values = {url, path, *path.split("/"), *iter_form_values(query), *iter_body_values(body)}
    values |= {unquote_plus(path), *map(unquote_plus, path.split("/"))}
    # `outline` replaces numbers itself.
    chosen = {value for value in values if len(value) >= VALUE_CHARACTERS and not value.isdecimal()}
    longest = sorted(chosen, key=len, reverse=True)[:MAX_VALUES]
    escaped = {form for value in longest if not value.isalnum() for form in iter_escaped(value)}
    return sorted({*longest, *escaped}, key=len, reverse=True)


def digest(text: str):
    return blake2b(text.encode(errors="replace"), digest_size=16).digest()


def answer_likeness(text: str, size: int, url: str, sent: str):
    """Equal for answers that differ only in what usually varies or repeats the request. `text` is at
    least the compared start of an answer, and `size` is the size of all of it."""
    start = text[:COMPARED_CHARACTERS]
    for value in sent_values(url, sent):
        if value in start:
            start = start.replace(value, MARK)
    return digest(f"{size if len(text) > COMPARED_CHARACTERS else 0} {outline(start)}")


def path_likeness(url: str):
    """The path, equal for those that differ only in numbers and tokens."""
    return re.sub(r"\d+", MARK, outline(url.partition("?")[0]))


class Answer(NamedTuple):
    """What the exchanges of a group share besides their path. A callback has no status."""

    method: str | None
    """This and `host` are None when the recorder saw only the response."""
    host: str | None
    status: int | None
    type: str
    likeness: bytes | None
    """None when the turn had too many groups to compare more answers."""

    @property
    def kind(self):
        """What stands out in a scan whose answers all differ."""
        return self.method, self.host, self.status, self.type


@dataclass(slots=True)
class Group:
    path: str | None
    """None for the further paths of an answer that many paths gave."""
    alike: bool
    """Whether its answers were compared."""
    row: int | None = None
    """What later exchanges refer to in the timeline: the group's own row, or its first saved callback. The
    recorder sets it."""
    saved: int = 0


@dataclass(frozen=True, slots=True)
class Choice:
    """Whether to save an exchange's bodies. `omitted` says why not."""

    group: Group
    omitted: Omission | None


@final
class Samples:
    """The groups of the current turn and what the run may still save. Used by the recorder's thread only."""

    def __init__(self):
        self._groups: dict[Answer, dict[str | None, Group]] = {}
        self._kinds: Counter[tuple[str | None, str | None, int | None, str]] = Counter()
        """How many exchanges of each kind the turn has saved."""
        self._count = 0
        """The turn's groups so far."""
        self._turn = -1
        self._run_left = RUN_BYTES
        self._turn_left = 0

    def choose(self, turn: int, path: str, answer: Answer, size: int):
        """Decide on an exchange with `size` bytes of body text."""
        # Packets can arrive slightly out of order. A late one joins the current turn.
        if turn > self._turn:
            self._turn = turn
            self._groups = {}
            self._kinds.clear()
            self._count = 0
            self._turn_left = max(LEAST_PER_TURN, min(MOST_PER_TURN, self._run_left // 10))
        group = self._find(path, answer)
        if not size:
            return Choice(group, None)
        if group.alike and group.saved >= SAMPLES:
            return Choice(group, Omission.ALIKE)
        kind = answer.kind
        rare = self._kinds[kind] < SAMPLES if kind in self._kinds else len(self._kinds) < MAX_KINDS
        # Answers that were not compared have no samples that could stand for them.
        if (size > self._turn_left or not group.alike) and not rare:
            return Choice(group, Omission.TURN_LIMIT)
        group.saved += 1
        if rare:
            self._kinds[kind] += 1
        self._turn_left -= size
        self._run_left -= size
        return Choice(group, None)

    def _find(self, path: str, answer: Answer) -> Group:
        paths = self._groups.get(answer, {})
        # None stands for all further paths.
        key = path if path in paths or len(paths) < SAME_ANSWER_PATHS else None
        if group := paths.get(key):
            return group
        if self._count >= MAX_GROUPS and answer.likeness is not None:
            return self._find(path, answer._replace(likeness=None))
        if self._count >= 2 * MAX_GROUPS:
            # A target can vary even the content type without end. What is forgotten here gets a second group.
            self._groups.clear()
            self._count = MAX_GROUPS
        group = Group(key, alike=answer.likeness is not None)
        self._count += 1
        self._groups.setdefault(answer, {})[key] = group
        return group
