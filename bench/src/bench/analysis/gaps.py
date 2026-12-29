"""What is missing from a timeline, sorted by what was lost."""

import re
from collections.abc import Iterable, Iterator
from enum import StrEnum
from typing import NamedTuple

from bench.analysis.database import Moment
from bench.capture.events import GapKind
from bench.records import Record


class Problem(StrEnum):
    """What puts a whole timeline in doubt."""

    MISSING = "missing"
    UNREADABLE = "unreadable"
    EMPTY = "empty"
    INCOMPLETE = "incomplete"
    """It has no final row."""


WEB = frozenset({GapKind.REQUESTS, GapKind.PACKETS, GapKind.DETAILS, GapKind.RESPONSES, GapKind.TRAFFIC})
"""Without web traffic, the turns of a run are still all known."""

SAMPLES = 5


class GapRow(NamedTuple):
    id: int
    time: Moment
    kind: GapKind
    amount: int
    detail: str


class GapLine(Record):
    """Equal gaps of a turn."""

    kind: GapKind
    count: int
    samples: tuple[str, ...]
    """What was reported, once for all texts that differ only in their numbers."""


def iter_gap_lines(gaps: Iterable[GapRow]) -> Iterator[GapLine]:
    """One line for each kind, in the order in which the kinds came up."""
    kinds: dict[GapKind, list[GapRow]] = {}
    for gap in gaps:
        kinds.setdefault(gap.kind, []).append(gap)
    for kind, same in kinds.items():
        shapes: dict[str, str] = {}
        for gap in same:
            _ = shapes.setdefault(re.sub(r"\d+", "0", gap.detail), gap.detail)
        count = sum(gap.amount for gap in same)
        yield GapLine(kind=kind, count=count, samples=tuple(shapes.values())[:SAMPLES])
