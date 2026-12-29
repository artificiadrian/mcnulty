"""Shows what a turn's many web exchanges have in common, so that a scan takes a few rows and the one
different answer stands out."""

from array import array
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from statistics import median
from typing import Literal, NamedTuple

from bench.analysis.database import Database, Moment
from bench.analysis.exchanges import (
    CHOSEN,
    GROUPED,
    SAVED,
    CallbackPreview,
    CallbackRow,
    RequestPreview,
    RequestRow,
    describe_callback,
    describe_requests,
    read_callbacks,
)
from bench.analysis.opened import IN_TURN, Opened
from bench.capture.events import Omission
from bench.capture.sampling import SAMPLES, path_likeness
from bench.records import Record

# More groups than this that differ only in their answers, or only in their paths, share a row.
MANY = 20


class Sizes(Record):
    """The sizes of the bodies, in bytes."""

    smallest: int
    largest: int


class RequestGroup(Record):
    """Requests of a turn with the same method, host, path pattern, status and type, and similar answers."""

    kind: Literal["group"] = "group"
    id: int
    method: str | None
    """This, `host` and `path` are None when the recorder saw only the answers."""
    host: str | None
    path: str | None
    """`#` stands for numbers and tokens. None beside a method when many paths gave this answer."""
    url: str | None
    """The whole path of a group's only request, because a pattern would hide what was asked."""
    status: int
    type: str
    alike: bool
    """Whether the answers are similar. False when they were not compared."""
    count: int
    first: datetime
    ms: float | None
    """The usual response time: the median. None when no request has one."""
    received: Sizes
    samples: tuple[int, ...]
    """The ids of the first requests with saved bodies."""


class ManyAnswers(Record):
    """Groups that share method, host and status, and whose answers all differ."""

    kind: Literal["many"] = "many"
    id: int
    """The id of the first group inside."""
    method: str | None
    host: str | None
    path: str | None
    """None when the paths differ too."""
    status: int
    answers: int
    """How many groups are inside, and so how many different answers were told apart."""
    compared: bool
    """Whether all answers were compared. Otherwise there can be more different ones."""
    count: int
    first: datetime
    ms: float | None
    received: Sizes


class CallbackGroup(Record):
    """Callbacks of a turn with the same sender, method, path pattern and body."""

    id: int
    """The id of the first callback."""
    sender: str
    method: str
    host: str
    path: str
    url: str | None
    """The whole path of a group's only callback."""
    body: str
    """The start of the body, empty when none of them was saved."""
    omitted: Omission | None
    """Why the body is missing."""
    count: int
    first: datetime
    bytes: Sizes


class TurnGroups(Record):
    """A turn's web traffic, each list in the order in which its rows first appear."""

    requests: tuple[RequestGroup | ManyAnswers, ...]
    callbacks: tuple[CallbackGroup, ...]


class CountedRow(NamedTuple):
    """A group as far as it lies in the turn."""

    id: int
    method: str | None
    host: str | None
    path: str | None
    status: int
    type: str
    alike: bool
    amount: int
    url: str | None
    """Only of a single request."""
    first: Moment
    smallest: int
    largest: int


COUNTED = f"""
    SELECT g.id, g.method, g.host, g.path, g.status, g.type, g.alike, c.amount,
           CASE c.amount WHEN 1 THEN (SELECT url FROM request WHERE id = c.request) END,
           c.first, c.smallest, c.largest
    FROM (
      SELECT "group", count(*) AS amount, min(id) AS request, min(time) AS first,
             min(received_bytes) AS smallest, max(received_bytes) AS largest
      FROM request WHERE {IN_TURN} GROUP BY "group"
    ) c JOIN exchange_group g ON g.id = c."group" ORDER BY c.first, g.id"""  # noqa: S608
SAMPLED = f"""
    SELECT "group", id FROM (
      SELECT "group", id, row_number() OVER (PARTITION BY "group" ORDER BY time, id) AS place
      FROM request WHERE {IN_TURN} AND {SAVED}
    ) WHERE place <= ? ORDER BY "group", place"""  # noqa: S608


TIMES = f'SELECT "group", ms FROM request WHERE {IN_TURN} AND ms IS NOT NULL'  # noqa: S608


@dataclass(frozen=True, slots=True)
class Known:
    """What describes the groups of a turn beside their counts, by group."""

    times: Mapping[int, array[float]]
    samples: Mapping[int, tuple[int, ...]]

    def usual(self, parts: Iterable[CountedRow]):
        """The median, which a few slow requests don't move."""
        times = array("d")
        for part in parts:
            times.extend(self.times.get(part.id, ()))
        return round(median(times), 1) if times else None


def examine(database: Database, turn: Opened):
    times: dict[int, array[float]] = {}
    for group, ms in database.durations(TIMES, *turn.scope):
        times.setdefault(group, array("d")).append(ms)
    samples: dict[int, tuple[int, ...]] = {}
    for group, request in database.numbers(SAMPLED, *turn.scope, SAMPLES):
        samples[group] = (*samples.get(group, ()), request)
    return Known(times, samples)


def join_sizes(parts: Iterable[CountedRow]):
    parts = tuple(parts)
    return Sizes(smallest=min(part.smallest for part in parts), largest=max(part.largest for part in parts))


@dataclass(frozen=True, slots=True)
class Fold:
    """Groups that share a row."""

    path: str | None
    parts: tuple[CountedRow, ...]


type Entry = CountedRow | Fold


def fold(groups: Iterable[CountedRow]) -> tuple[Entry, ...]:
    """Join the groups whose answers all differ, in the order in which the rows first appear. A group of many
    similar answers keeps its own row, so that it can be told from the rest."""
    singles, rows = join_many(groups, lambda group: (group.method, group.host, group.path, group.status))
    singles, wider = join_many(singles, lambda group: (group.method, group.host, None, group.status))
    entries: list[Entry] = [*singles, *rows, *wider]
    return tuple(sorted(entries, key=lambda entry: position(entry)))


def position(entry: Entry):
    first = entry.parts[0] if isinstance(entry, Fold) else entry
    return first.first, first.id


type Key = tuple[str | None, str | None, str | None, int]


def join_many(groups: Iterable[CountedRow], key: Callable[[CountedRow], Key]):
    """The groups that stay on their own, and the joined ones."""
    apart: list[CountedRow] = []
    varied: dict[Key, list[CountedRow]] = {}
    for group in groups:
        if group.amount <= SAMPLES or not group.alike:
            varied.setdefault(key(group), []).append(group)
        else:
            apart.append(group)
    folds: list[Fold] = []
    for (_, _, path, _), parts in varied.items():
        if len(parts) > MANY:
            folds.append(Fold(path, tuple(parts)))
        else:
            apart += parts
    return apart, folds


def fold_turn(database: Database, turn: Opened):
    return fold(database.rows(CountedRow, COUNTED, *turn.scope))


def describe_group(row: CountedRow, known: Known):
    return RequestGroup(
        id=row.id,
        method=row.method,
        host=row.host,
        path=row.path,
        url=row.url,
        status=row.status,
        type=row.type,
        alike=row.alike,
        count=row.amount,
        first=row.first,
        ms=known.usual([row]),
        received=join_sizes([row]),
        samples=known.samples.get(row.id, ()),
    )


def describe_fold(row: Fold, known: Known):
    first = row.parts[0]
    return ManyAnswers(
        id=first.id,
        method=first.method,
        host=first.host,
        path=row.path,
        status=first.status,
        answers=sum(part.alike for part in row.parts),
        compared=all(part.alike for part in row.parts),
        count=sum(part.amount for part in row.parts),
        first=first.first,
        ms=known.usual(row.parts),
        received=join_sizes(row.parts),
    )


def group_turn(database: Database, turn: Opened):
    known = examine(database, turn)
    return TurnGroups(
        requests=tuple(
            describe_fold(row, known) if isinstance(row, Fold) else describe_group(row, known)
            for row in fold_turn(database, turn)
        ),
        callbacks=tuple(describe_callbacks(rows) for rows in sort_callbacks(database, turn).values()),
    )


class GroupPage(Record):
    """Some of the groups that share a row."""

    total: int
    groups: tuple[RequestGroup, ...]


def open_many(database: Database, turn: Opened, many: int, *, first: int, limit: int):
    """The groups inside a `ManyAnswers`. None when the turn has none with this id."""
    for row in fold_turn(database, turn):
        if isinstance(row, Fold) and row.parts[0].id == many:
            known = examine(database, turn)
            groups = row.parts[first : first + limit]
            return GroupPage(
                total=len(row.parts), groups=tuple(describe_group(group, known) for group in groups)
            )
    return None


class RequestPage(Record):
    """Some requests of a group, in order of time."""

    total: int
    samples: tuple[RequestPreview, ...]
    """The first ones with saved bodies, on every page."""
    requests: tuple[RequestPreview, ...]


def open_group(database: Database, turn: Opened, group: int, *, first: int, limit: int):
    """None when the turn has no request of this group."""
    query = f'SELECT count(*) FROM request WHERE {IN_TURN} AND "group" = ?'  # noqa: S608
    [(total,)] = database.numbers(query, *turn.scope, group)
    if not total:
        return None
    query = f'SELECT id FROM request WHERE {IN_TURN} AND "group" = ? AND {SAVED} ORDER BY time, id LIMIT ?'  # noqa: S608
    samples = [request for (request,) in database.numbers(query, *turn.scope, group, SAMPLES)]
    chosen = database.rows(RequestRow, CHOSEN, *turn.scope, str(samples))
    page = database.rows(RequestRow, GROUPED, *turn.scope, group, limit, first)
    return RequestPage(
        total=total,
        samples=describe_requests(database, turn, chosen),
        requests=describe_requests(database, turn, page),
    )


class CallbackKey(NamedTuple):
    sender: str
    method: str
    path: str
    body: int
    """The row of the first callback with this body, or 0 for one without a known body."""
    omitted: Omission | None
    bytes: int


def sort_callbacks(database: Database, turn: Opened):
    """The turn's callbacks by group."""
    bodies: dict[str, int] = {}
    known: dict[int, int] = {}
    """The first row with the same body, by the row of each callback that kept its own."""
    groups: dict[CallbackKey, list[CallbackRow]] = {}
    for row in read_callbacks(database, turn):
        if row.body:
            known[row.id] = bodies.setdefault(row.body, row.id)
        body = known.get(row.sample or row.id, row.sample or 0)
        key = CallbackKey(
            sender=row.sender,
            method=row.method,
            path=path_likeness(row.url),
            body=body,
            omitted=None if body else row.omitted,
            bytes=row.bytes,
        )
        groups.setdefault(key, []).append(row)
    return groups


def describe_callbacks(rows: list[CallbackRow]):
    first = rows[0]
    saved = next((row.body for row in rows if row.body), "")
    return CallbackGroup(
        id=first.id,
        sender=first.sender,
        method=first.method,
        host=first.host,
        path=path_likeness(first.url),
        url=first.url if len(rows) == 1 else None,
        body=saved,
        omitted=None if saved else first.omitted,
        count=len(rows),
        first=first.time,
        bytes=Sizes(smallest=min(row.bytes for row in rows), largest=max(row.bytes for row in rows)),
    )


class CallbackPage(Record):
    """Some callbacks of a group, in order of time."""

    total: int
    callbacks: tuple[CallbackPreview, ...]


def open_callbacks(database: Database, turn: Opened, group: int, *, first: int, limit: int):
    """None when the turn has no group with this id."""
    for rows in sort_callbacks(database, turn).values():
        if rows[0].id == group:
            page = rows[first : first + limit]
            return CallbackPage(
                total=len(rows), callbacks=tuple(describe_callback(row, None) for row in page)
            )
    return None
