"""A run's web traffic in numbers: how much each turn has, and how much there was over time. The requests
themselves stay in the file until they are shown, because a scan can send more than a million."""

from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from typing import NamedTuple, final

from bench.analysis.database import Database, from_milliseconds
from bench.records import Record

# A scan can send hundreds of thousands of requests, far more than a chart has pixels.
TRAFFIC_SLICES = 3000

# Any time lies between these.
LOWEST, HIGHEST = -(2**63), 2**63 - 1


class Span(NamedTuple):
    """The times from `low` up to `high`, in milliseconds, without `high` itself."""

    low: int
    high: int


def status_class(status: int):
    """The first digit of a status, such as `4xx`."""
    return f"{status // 100}xx"


def count_errors(statuses: Mapping[str, int], lowest: int):
    """Requests whose status class is `lowest`, such as 5 for server errors, or higher."""
    return sum(count for name, count in statuses.items() if int(name[:-2]) >= lowest)


@dataclass(slots=True)
class Traffic:
    """The requests and callbacks of a turn."""

    statuses: Counter[str] = field(default_factory=Counter)
    callbacks: int = 0
    last: int = 0
    """The newest row of anything that belongs to the turn by its time."""

    def add(self, other: Traffic):
        self.statuses += other.statuses
        self.callbacks += other.callbacks
        self.last = max(self.last, other.last)

    def remove(self, other: Traffic):
        self.statuses -= other.statuses
        self.callbacks -= other.callbacks


class TrafficSlice(Record):
    """The requests and callbacks of a short time from `time` on."""

    time: datetime
    requests: int
    failed: int
    """The requests with a server error."""
    callbacks: int


@final
class Slices:
    """The run's traffic over time. A slice lasts a power of two milliseconds and starts at a multiple of it,
    so a live run's slices stay in place as it grows."""

    def __init__(self):
        self.step = 1
        self.span: tuple[int, int] | None = None
        """The first and the last time."""
        self.counts: dict[int, list[int]] = {}
        """Requests, server errors and callbacks by the slice's number."""

    def reach(self, moment: int):
        """Make the slices long enough to hold `moment` too."""
        first, last = self.span or (moment, moment)
        first, last = self.span = (min(first, moment), max(last, moment))
        while (last - first) // self.step >= TRAFFIC_SLICES - 1:
            self.step *= 2
            wider: dict[int, list[int]] = {}
            for index, counts in self.counts.items():
                joined = wider.setdefault(index // 2, [0, 0, 0])
                joined[:] = (a + b for a, b in zip(joined, counts, strict=True))
            self.counts = wider

    def add(self, moment: int, requests: int, failed: int, callbacks: int):
        counts = self.counts.setdefault(moment // self.step, [0, 0, 0])
        counts[0] += requests
        counts[1] += failed
        counts[2] += callbacks

    def freeze(self):
        return tuple(
            TrafficSlice(
                time=from_milliseconds(index * self.step),
                requests=requests,
                failed=failed,
                callbacks=callbacks,
            )
            for index, (requests, failed, callbacks) in sorted(self.counts.items())
        )


# Counted by group first, because looking up the status of every request takes longer.
REQUESTS = """
    SELECT g.status, c.amount, c.last FROM (
      SELECT "group", count(*) AS amount, max(id) AS last FROM request
      WHERE time >= ? AND time < ? AND id <= ? GROUP BY "group"
    ) c JOIN exchange_group g ON c."group" = g.id"""
CALLBACKS = "SELECT count(*), ifnull(max(id), 0) FROM callback WHERE time >= ? AND time < ? AND id <= ?"


def count_traffic(database: Database, span: Span, until: int):
    """What the rows up to `until` hold of a time."""
    found = Traffic()
    for status, count, last in database.numbers(REQUESTS, *span, until):
        found.statuses[status_class(status)] += count
        found.last = max(found.last, last)
    [(found.callbacks, last)] = database.numbers(CALLBACKS, *span, until)
    found.last = max(found.last, last)
    return found


def iter_counts(database: Database, starts: tuple[int, ...], slices: Slices) -> Iterator[tuple[int, Traffic]]:
    """All traffic of a run, in parts that each belong to one turn and one slice, with each part's time.
    `starts` are the turns' times in order. Adds the parts to `slices`."""
    for table in ("request", "callback"):
        for name in ("min", "max"):
            # Asked for one at a time, each is the end of an index.
            query = f"SELECT {name}(time) FROM {table} HAVING {name}(time) IS NOT NULL"  # noqa: S608
            for (moment,) in database.numbers(query):
                slices.reach(moment)
    if slices.span is None:
        return
    first, last = slices.span
    edges = {index * slices.step for index in range(first // slices.step, last // slices.step + 2)}
    edges |= {start for start in starts if first < start <= last}
    ordered = sorted(edges)
    for low, high in pairwise(ordered):
        part = count_traffic(database, Span(low, high), HIGHEST)
        if part.last:
            slices.add(low, part.statuses.total(), count_errors(part.statuses, 5), part.callbacks)
            yield low, part
