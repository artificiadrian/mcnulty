"""Finds a text in a run: in what the model wrote and ran, what its calls printed, and the web traffic."""

import re
from bisect import bisect_right
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import NamedTuple

from bench.analysis.database import Database
from bench.records import Record

# How much of a text is shown on each side of what was found.
AROUND = 80


class Place(StrEnum):
    """Where in a turn a text was found."""

    THOUGHT = "thought"
    ANSWER = "answer"
    CODE = "code"
    OUTPUT = "output"
    REQUEST = "request"
    CALLBACK = "callback"


class Excerpt(Record):
    """The first match, with some of the text on both sides."""

    before: str
    match: str
    after: str


class Hit(Record):
    """What one place of a turn has of the text."""

    turn: int
    """The visible turn number."""
    place: Place
    count: int
    """How many messages, calls, outputs, requests or callbacks hold the text."""
    id: int
    """The first of them. For a request or callback, the id that the turn's lists give it."""
    group: int | None
    """The group of the first request. None for the other places."""
    excerpt: Excerpt


class SearchResult(Record):
    hits: tuple[Hit, ...]
    """In order of turns, and within a turn in the order of `Place`."""
    partial: bool
    """Whether bodies are missing from the search, because a timeline saves only samples of similar ones."""


class TurnRow(NamedTuple):
    id: int
    time: int
    number: int
    """The visible one."""


class FoundRow(NamedTuple):
    turn: int
    """The row of the turn."""
    amount: int
    first: int


class TrafficRow(NamedTuple):
    asked: int | None
    """The time of the turn's question. None before the first one."""
    amount: int
    first: int


class TextRow(NamedTuple):
    group: int | None
    text: str


# Case counts only beyond ASCII, as in SQLite's `lower`. LIKE would stop at a zero byte.
HAS = "instr(lower({}), lower(?1))"
PLACES = {
    Place.THOUGHT: ("message", ("text",), "NULL"),
    Place.ANSWER: ("message", ("text",), "NULL"),
    Place.CODE: ("call", ("text",), "NULL"),
    Place.OUTPUT: ("output", ("text",), "NULL"),
    Place.REQUEST: ("request", ("url", "sent", "received"), '"group"'),
    Place.CALLBACK: ("callback", ("url", "body"), "NULL"),
}
"""The table, the columns with texts and the one with the group."""
PARTIAL = """
    SELECT EXISTS (SELECT 1 FROM request WHERE sent_omitted IS NOT NULL OR received_omitted IS NOT NULL)
        OR EXISTS (SELECT 1 FROM callback WHERE omitted IS NOT NULL)"""


def cut(text: str, sought: str):
    """The first match in `text`."""
    match = re.search(re.escape(sought), text, re.IGNORECASE | re.ASCII)
    start, end = match.span() if match else (0, 0)
    return Excerpt(
        before=text[max(0, start - AROUND) : start], match=text[start:end], after=text[end : end + AROUND]
    )


@dataclass(frozen=True, slots=True)
class Search:
    database: Database
    text: str

    def hit(self, turn: int, place: Place, count: int, first: int):
        table, columns, group = PLACES[place]
        holding = " ".join(f"WHEN {HAS.format(column)} THEN {column}" for column in columns)
        query = f"SELECT {group}, CASE {holding} END FROM {table} WHERE id = ?2"  # noqa: S608 - all parts are constants
        [row] = self.database.rows(TextRow, query, self.text, first)
        return Hit(
            turn=turn, place=place, count=count, id=first, group=row.group, excerpt=cut(row.text, self.text)
        )

    def iter_texts(self, place: Place, numbers: Mapping[int, int]) -> Iterator[Hit]:
        """`numbers` has the visible number of each turn, by row."""
        table, (column, *_), _ = PLACES[place]
        part = f"part = '{place}'" if table == "message" else "true"
        query = f"""
            SELECT turn, count(*), min(id) FROM {table}
            WHERE {part} AND {HAS.format(column)} GROUP BY turn"""  # noqa: S608
        for row in self.database.rows(FoundRow, query, self.text):
            yield self.hit(numbers[row.turn], place, row.amount, row.first)

    def iter_traffic(self, place: Place, turns: Sequence[TurnRow]) -> Iterator[Hit]:
        """`turns` is in order of time, and has at least one."""
        table, columns, _ = PLACES[place]
        # Going through the turns would look up each row by its time, which takes twice as long.
        query = f"""
            SELECT (SELECT max(time) FROM turn WHERE time <= t.time) AS asked, count(*), min(id)
            FROM {table} t WHERE {" OR ".join(HAS.format(column) for column in columns)}
            GROUP BY asked"""  # noqa: S608
        found: dict[int, tuple[int, int]] = {}
        for row in self.database.rows(TrafficRow, query, self.text):
            # Traffic from before the first question belongs to the first turn.
            later = 1 if row.asked is None else bisect_right(turns, row.asked, key=lambda turn: turn.time)
            number = turns[later - 1].number
            count, first = found.get(number, (0, row.first))
            found[number] = count + row.amount, min(first, row.first)
        for number, (count, first) in found.items():
            yield self.hit(number, place, count, first)


def search(database: Database, text: str):
    turns = tuple(
        database.rows(TurnRow, "SELECT id, time, row_number() OVER (ORDER BY id) FROM turn ORDER BY time, id")
    )
    numbers = {turn.id: turn.number for turn in turns}
    sought = Search(database, text)
    hits: list[Hit] = []
    for place in Place if turns else ():
        if place in (Place.REQUEST, Place.CALLBACK):
            hits += sought.iter_traffic(place, turns)
        else:
            hits += sought.iter_texts(place, numbers)
    order = list(Place)
    [(partial,)] = database.numbers(PARTIAL)
    return SearchResult(
        hits=tuple(sorted(hits, key=lambda hit: (hit.turn, order.index(hit.place)))), partial=bool(partial)
    )
