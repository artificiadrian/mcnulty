"""What a turn holds once it is opened, read from the timeline.

A turn is shown as of its revision: rows that came later are left out. So a page gets what fits the list it
has, however far the run has gone on since, and the server need not remember what it sent.
"""

from dataclasses import dataclass
from typing import NamedTuple

from bench.analysis.database import Database
from bench.analysis.printed import Printed, read_output
from bench.analysis.story import labelled
from bench.analysis.traffic import HIGHEST, LOWEST, Span
from bench.capture.events import RUN, Language
from bench.records import Record


@dataclass(frozen=True, slots=True)
class Opened:
    """A turn at one revision."""

    row: int
    span: Span
    """The times whose traffic belongs to it."""
    until: int
    """The newest row that counts."""

    @property
    def scope(self):
        """The values for `IN_TURN`."""
        return (*self.span, self.until)


IN_TURN = "time >= ? AND time < ? AND id <= ?"
"""Chooses a turn's rows of a table that holds only times."""

TURN = "SELECT id, time FROM turn WHERE id <= ? ORDER BY id LIMIT 1 OFFSET ?"
EARLIER = "SELECT count(*) FROM turn WHERE id <= ? AND (time, id) < (?, ?)"
NEXT = "SELECT time FROM turn WHERE id <= ? AND (time, id) > (?, ?) ORDER BY time, id LIMIT 1"


def open_turn(database: Database, number: int, revision: int):
    """The turn with a visible number. None when the timeline did not have it at that revision."""
    if number < 1:
        return None
    for row, time in database.numbers(TURN, revision, number - 1):
        [(earlier,)] = database.numbers(EARLIER, revision, time, row)
        high = next((later for (later,) in database.numbers(NEXT, revision, time, row)), HIGHEST)
        return Opened(row, Span(time if earlier else LOWEST, high), revision)
    return None


class CallRow(NamedTuple):
    id: int
    choice: int | None
    name: str
    text: str
    language: Language | None


class OutputRow(NamedTuple):
    id: int
    call: int | None
    text: str


@dataclass(frozen=True, slots=True)
class Step:
    call: CallRow | None = None
    output: Printed | None = None
    printed: int | None = None
    """The row of the output."""


def read_steps(database: Database, turn: Opened):
    """The turn's calls with their outputs. An output that no call matches is a step of its own."""
    steps = {
        call.id: Step(call=call)
        for call in database.rows(
            CallRow,
            "SELECT id, choice, name, text, language FROM call WHERE turn = ? AND id <= ?",
            turn.row,
            turn.until,
        )
    }
    query = "SELECT id, call, text FROM output WHERE turn = ? AND id <= ?"
    for output in database.rows(OutputRow, query, turn.row, turn.until):
        step = steps.get(output.call) if output.call else None
        call = step.call if step else None
        steps[call.id if call else output.id] = Step(
            call=call, output=read_output(call.name if call else None, output.text), printed=output.id
        )
    return tuple(step for _, step in sorted(steps.items()))


class AnswerRow(NamedTuple):
    choice: int | None
    text: str


def read_answer(database: Database, turn: Opened):
    query = "SELECT choice, text FROM message WHERE turn = ? AND id <= ? AND part = 'answer' ORDER BY id"
    return "\n\n".join(
        labelled(row.text, row.choice) for row in database.rows(AnswerRow, query, turn.row, turn.until)
    )


class TextRow(NamedTuple):
    id: int
    text: str


def read_error(database: Database, turn: Opened):
    """The whole body of a failed model call."""
    query = "SELECT id, text FROM failure WHERE turn = ? AND id <= ?"
    return next((row.text for row in database.rows(TextRow, query, turn.row, turn.until)), None)


class KeptCall(Record):
    call: int
    turn: int | None
    """The visible turn number. None when no output names the call."""


@dataclass(frozen=True, slots=True)
class Compaction:
    notes: str
    kept: tuple[KeptCall, ...]


class HeaderRow(NamedTuple):
    turn: int
    """The visible number."""
    start: str


HEADERS = """
    SELECT (SELECT count(*) FROM turn t WHERE t.id <= o.turn), substr(o.text, 1, 64)
    FROM output o JOIN call c ON c.id = o.call WHERE c.name = ? AND o.id <= ? ORDER BY o.turn, o.call"""


def read_compaction(database: Database, turn: Opened):
    query = "SELECT id, notes FROM compaction WHERE turn = ? AND id <= ?"
    for row in database.rows(TextRow, query, turn.row, turn.until):
        turns: dict[int, int] = {}
        for header in database.rows(HeaderRow, HEADERS, RUN, turn.until):
            if (call := read_output(RUN, header.start).call) is not None:
                _ = turns.setdefault(call, header.turn)
        query = "SELECT number FROM kept_call WHERE compaction = ? ORDER BY position"
        numbers = dict.fromkeys(number for (number,) in database.numbers(query, row.id))
        kept = tuple(KeptCall(call=number, turn=turns.get(number)) for number in numbers)
        return Compaction(row.text, kept)
    return None
