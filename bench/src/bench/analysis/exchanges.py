"""The web requests and callbacks of a turn, as the page lists them."""

import hashlib
from collections.abc import Iterable
from datetime import datetime
from typing import NamedTuple

from bench.analysis.database import Database, Moment
from bench.analysis.opened import IN_TURN, Opened
from bench.capture.events import Omission
from bench.records import Record

# How many bars the chart of a turn's response times has at most.
TURN_BARS = 300


class SentPreview(Record):
    method: str
    host: str
    url: str
    omitted: Omission | None
    bytes: int


class RequestPreview(Record):
    id: int
    """Its row in the timeline, which never changes."""
    index: int
    """The request's position in its turn, which stays the same in a filtered list."""
    time: datetime
    status: int
    ms: float | None
    sent: SentPreview | None
    type: str
    received_omitted: Omission | None
    received_bytes: int
    sent_preview: str | None
    received_preview: str | None
    sample: int | None
    """The position of a similar request with its bodies. None when this one was not left out for it, or when
    the similar one is in the turn before."""


class RequestRow(NamedTuple):
    id: int
    place: int
    time: Moment
    group: int
    method: str | None
    host: str | None
    status: int
    type: str
    url: str | None
    ms: float | None
    sent_bytes: int | None
    received_bytes: int
    sent: str | None
    received: str | None
    sent_omitted: Omission | None
    received_omitted: Omission | None


# The joins are crossed because SQLite would otherwise start with the groups and sort every request.
PAGE = f"""
    WITH placed AS (
      SELECT id, "group", row_number() OVER (ORDER BY time, id) - 1 AS place FROM request WHERE {IN_TURN}
    )
    SELECT r.id, p.place, r.time, g.id, g.method, g.host, g.status, g.type, r.url, r.ms, r.sent_bytes,
           r.received_bytes, r.sent, r.received, r.sent_omitted, r.received_omitted
    FROM placed p CROSS JOIN exchange_group g ON g.id = p."group" CROSS JOIN request r ON r.id = p.id
    WHERE """  # noqa: S608 - all parts are constants
LISTED = f"{PAGE} g.status >= ? ORDER BY p.place LIMIT ? OFFSET ?"
GROUPED = f'{PAGE} p."group" = ? ORDER BY p.place LIMIT ? OFFSET ?'
CHOSEN = f"{PAGE} r.id IN (SELECT value FROM json_each(?)) ORDER BY p.place"  # noqa: S608
SAVED = "(sent IS NOT NULL OR received IS NOT NULL)"
SAMPLE = f'SELECT time, id FROM request WHERE {IN_TURN} AND "group" = ? AND {SAVED} ORDER BY time, id LIMIT 1'  # noqa: S608
AMOUNT = """
    SELECT count(*) FROM request r CROSS JOIN exchange_group g ON g.id = r."group"
    WHERE r.time >= ? AND r.time < ? AND r.id <= ? AND g.status >= ?"""
MOMENT = f"SELECT time, id FROM request WHERE {IN_TURN} AND id = ?"  # noqa: S608
POSITION = f"SELECT count(*) FROM request WHERE {IN_TURN} AND (time, id) < (?, ?)"  # noqa: S608

LOWEST_ERROR = 400
# SQLite takes a negative limit for none.
NO_LIMIT = -1


def preview_revision(text: str | None):
    return hashlib.sha256(text.encode()).hexdigest() if text else None


def describe_requests(database: Database, turn: Opened, rows: Iterable[RequestRow]):
    samples: dict[int, int | None] = {}
    """The position of the first request with a saved body, by group."""

    def find_sample(row: RequestRow):
        if Omission.ALIKE not in (row.sent_omitted, row.received_omitted):
            return None
        if row.group not in samples:
            samples[row.group] = None
            for found in database.numbers(SAMPLE, *turn.scope, row.group):
                [(samples[row.group],)] = database.numbers(POSITION, *turn.scope, *found)
        return samples[row.group]

    return tuple(
        RequestPreview(
            id=row.id,
            index=row.place,
            time=row.time,
            status=row.status,
            ms=row.ms,
            sent=SentPreview(
                method=row.method, host=row.host, url=row.url, omitted=row.sent_omitted, bytes=row.sent_bytes
            )
            if row.method is not None
            and row.host is not None
            and row.url is not None
            and row.sent_bytes is not None
            else None,
            type=row.type,
            received_omitted=row.received_omitted,
            received_bytes=row.received_bytes,
            sent_preview=preview_revision(row.sent),
            received_preview=preview_revision(row.received),
            sample=find_sample(row),
        )
        for row in rows
    )


def list_requests(
    database: Database, turn: Opened, *, first: int = 0, limit: int | None = None, only_errors: bool = False
):
    """`limit` of the turn's requests in order of time, without the first `first`."""
    values = (LOWEST_ERROR if only_errors else 0, NO_LIMIT if limit is None else limit, first)
    return describe_requests(database, turn, database.rows(RequestRow, LISTED, *turn.scope, *values))


class Bodies(Record):
    """The start of each body, empty when it was not saved."""

    sent: str
    received: str


class BodyRow(NamedTuple):
    sent: str | None
    received: str | None


def read_bodies(database: Database, turn: Opened, request: int):
    """None when the turn has no such request."""
    query = f"SELECT sent, received FROM request WHERE {IN_TURN} AND id = ?"  # noqa: S608
    for row in database.rows(BodyRow, query, *turn.scope, request):
        return Bodies(sent=row.sent or "", received=row.received or "")
    return None


class Bar(Record):
    """The slowest time and the worst status of neighbouring requests."""

    ms: float | None
    status: int


class Bars(Record):
    """Every request of a turn in order, with neighbours joined in long turns."""

    size: int
    """How many requests a bar stands for. The last one can hold fewer."""
    bars: tuple[Bar, ...]


class BarRow(NamedTuple):
    ms: float | None
    status: int


BARS = """
    SELECT max(ms), max(status) FROM (
      SELECT r.ms, g.status, (row_number() OVER (ORDER BY r.time, r.id) - 1) / ? AS bar
      FROM request r CROSS JOIN exchange_group g ON g.id = r."group"
      WHERE r.time >= ? AND r.time < ? AND r.id <= ?
    ) GROUP BY bar ORDER BY bar"""


def draw_bars(database: Database, turn: Opened):
    [(count,)] = database.numbers(f"SELECT count(*) FROM request WHERE {IN_TURN}", *turn.scope)  # noqa: S608
    size = -(-count // TURN_BARS) or 1
    rows = database.rows(BarRow, BARS, size, *turn.scope)
    return Bars(size=size, bars=tuple(Bar(ms=row.ms, status=row.status) for row in rows))


class RequestList(Record):
    """A part of all requests of a turn, in order of time."""

    total: int
    """How many requests the whole list has."""
    first: int
    """How many of them come before this part."""
    chart: Bars
    """All requests of the turn, whatever the list leaves out."""
    requests: tuple[RequestPreview, ...]


def open_requests(
    database: Database,
    turn: Opened,
    *,
    first: int,
    limit: int,
    only_errors: bool = False,
    at: int | None = None,
):
    """The part from `first` on, or the one with the request `at`. None when the turn lacks that one."""
    if at is not None:
        moment = next(database.numbers(MOMENT, *turn.scope, at), None)
        if moment is None:
            return None
        [(place,)] = database.numbers(POSITION, *turn.scope, *moment)
        first, only_errors = page_start(place, limit), False
    [(total,)] = database.numbers(AMOUNT, *turn.scope, LOWEST_ERROR if only_errors else 0)
    return RequestList(
        total=total,
        first=first,
        chart=draw_bars(database, turn),
        requests=list_requests(database, turn, first=first, limit=limit, only_errors=only_errors),
    )


def page_start(place: int, limit: int):
    return place // limit * limit


class CallbackPreview(Record):
    """A request that another machine sent to the harness."""

    id: int
    time: datetime
    sender: str
    method: str
    host: str
    url: str
    body: str
    omitted: Omission | None
    bytes: int
    sample: int | None
    """The position of an equal callback with its body, as for a request."""


class CallbackList(Record):
    """A part of all callbacks of a turn, in order of time."""

    total: int
    first: int
    """How many of them come before this part."""
    callbacks: tuple[CallbackPreview, ...]


class CallbackRow(NamedTuple):
    id: int
    time: Moment
    sender: str
    method: str
    host: str
    url: str
    bytes: int
    body: str | None
    omitted: Omission | None
    sample: int | None


CALLBACKS = f"""
    SELECT id, time, sender, method, host, url, bytes, body, omitted, sample FROM callback
    WHERE {IN_TURN} ORDER BY time, id"""  # noqa: S608


def read_callbacks(database: Database, turn: Opened):
    return database.rows(CallbackRow, CALLBACKS, *turn.scope)


def list_callbacks(database: Database, turn: Opened, *, first: int, limit: int, at: int | None = None):
    """The part from `first` on, or the one with the callback `at`. None when the turn lacks that one."""
    rows = tuple(read_callbacks(database, turn))
    places = {row.id: place for place, row in enumerate(rows)}
    if at is not None:
        if at not in places:
            return None
        first = page_start(places[at], limit)
    return CallbackList(
        total=len(rows),
        first=first,
        callbacks=tuple(
            describe_callback(row, places.get(row.sample) if row.sample else None)
            for row in rows[first : first + limit]
        ),
    )


def describe_callback(row: CallbackRow, sample: int | None):
    return CallbackPreview(
        id=row.id,
        time=row.time,
        sender=row.sender,
        method=row.method,
        host=row.host,
        url=row.url,
        body=row.body or "",
        omitted=row.omitted,
        bytes=row.bytes,
        sample=sample,
    )
