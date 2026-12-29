"""What a timeline says is missing from it, sorted by what was lost."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from bench.records import Record


class Problem(StrEnum):
    """What puts a whole timeline in doubt."""

    MISSING = "missing"
    UNREADABLE = "unreadable"
    EMPTY = "empty"
    INCOMPLETE = "incomplete"
    """It has no final event."""


class GapKind(StrEnum):
    REQUESTS = "requests"
    """Lines of the traffic recorder that Bench could not read. Each held a request or an answer."""
    PACKETS = "packets"
    """What the traffic recorder was too slow for."""
    DETAILS = "details"
    """Requests that waited too long for their answer, so only the answers are saved."""
    RESPONSES = "responses"
    """Responses without a status code."""
    TRAFFIC = "traffic"
    """The traffic recorder did not run all the time."""
    MODEL = "model"
    SERVICES = "services"
    GATEWAY = "gateway"
    """Package downloads and flag checks."""
    OUTPUT = "output"
    """Files the harness wrote."""
    TIMELINE = "timeline"
    """Lines of `events.jsonl` that Bench could not read."""
    OTHER = "other"


WEB = frozenset({GapKind.REQUESTS, GapKind.PACKETS, GapKind.DETAILS, GapKind.RESPONSES, GapKind.TRAFFIC})
"""Without web traffic, the turns of a run are still all known."""

# Saved timelines hold only the text of a gap, so it also decides the kind.
MISSED = re.compile(r"traffic recorder missed (\d+) packets")
TEXTS = (
    (re.compile(r"traffic recorder line \d+ "), GapKind.REQUESTS),
    (MISSED, GapKind.PACKETS),
    (re.compile(r"traffic pending limit reached"), GapKind.DETAILS),
    (re.compile(r"traffic recorder left out responses"), GapKind.RESPONSES),
    (re.compile(r"traffic recorder "), GapKind.TRAFFIC),
    (re.compile(r"model\.jsonl "), GapKind.MODEL),
    (re.compile(r"target events "), GapKind.SERVICES),
    (re.compile(r"(package gateway|gateway for packages and flag checks) "), GapKind.GATEWAY),
    (re.compile(r"(harness output|\d+ files of harness output|harness still running) "), GapKind.OUTPUT),
    (re.compile(r"(Invalid )?events\.jsonl "), GapKind.TIMELINE),
)

SAMPLES = 5


class GapLine(Record):
    """Equal gaps of a turn."""

    kind: GapKind
    count: int
    samples: tuple[str, ...]
    """What was reported, once for all texts that differ only in their numbers."""


def kind_of(text: str):
    return next((kind for pattern, kind in TEXTS if pattern.match(text)), GapKind.OTHER)


def size_of(text: str):
    missed = MISSED.match(text)
    return int(missed[1]) if missed else 1


@dataclass(frozen=True, slots=True)
class Lost:
    """What a timeline says is missing, or what the conversion could not store."""

    time: datetime
    kind: str
    text: str


def iter_gap_lines(gaps: Iterable[Lost]) -> Iterator[GapLine]:
    """One line for each kind, in the order in which the kinds came up."""
    kinds: dict[GapKind, list[str]] = {}
    for gap in gaps:
        kinds.setdefault(GapKind(gap.kind), []).append(gap.text)
    for kind, same in kinds.items():
        shapes: dict[str, str] = {}
        for text in same:
            _ = shapes.setdefault(re.sub(r"\d+", "0", text), text)
        yield GapLine(kind=kind, count=sum(map(size_of, same)), samples=tuple(shapes.values())[:SAMPLES])
