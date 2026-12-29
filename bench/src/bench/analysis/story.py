"""Fold a run's timeline into the agent's turns. A turn's contents stay in the file until it is opened."""

import hashlib
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from heapq import merge
from operator import attrgetter
from typing import NamedTuple, final

from pydantic import Field, ValidationError

from bench.analysis.database import Database, Moment, from_milliseconds, to_milliseconds
from bench.analysis.gaps import WEB, GapLine, GapRow, Problem, iter_gap_lines
from bench.analysis.printed import own_output, read_output
from bench.analysis.traffic import (
    HIGHEST,
    LOWEST,
    Slices,
    Span,
    Traffic,
    TrafficSlice,
    count_traffic,
    iter_counts,
    status_class,
)
from bench.capture.events import COMPACT, FlagSource
from bench.capture.layout import Part, Stage
from bench.proxy.records import RefusalCode
from bench.records import Record, frozen


class ErrorDetail(Record):
    message: str = Field(pattern=r"\S")


class ErrorBody(Record):
    """The form of a model error that Bench's proxy and the providers send."""

    error: ErrorDetail


class Failure(Record):
    """Why the model gave no reply."""

    status: int
    message: str
    """The readable part of the body, or all of it when it has another form."""


def read_failure(status: int, text: str):
    try:
        message = ErrorBody.model_validate_json(text).error.message
    except ValidationError:
        message = text
    return Failure(status=status, message=message)


class CompactionFacts(Record):
    kept: int
    """How many calls the model asked to keep."""


class TurnFacts(Record):
    """What the timeline shows before a turn opens."""

    number: int
    asked: datetime
    replied: datetime | None = None
    ended: datetime | None = None
    """When the model was asked again, or the harness ended."""
    usd: float | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    thought: str = ""
    failure: Failure | None = None
    repeats: int | None = None
    """The first turn whose code printed the same. None for new or empty output."""
    exit: int | None = None
    """The exit status of the last failed call. None when none failed or it is unknown."""
    compaction: CompactionFacts | None = None
    gaps: tuple[GapLine, ...] = ()
    """What could not be recorded during the turn, assigned by time."""


class Turn(Record):
    """What is known of a turn before it opens."""

    facts: TurnFacts
    revision: int
    """The newest row that its contents depend on. Together with the turn's number it names one state of
    them, because rows are only added."""
    code: str
    """The first line of its first call."""
    called: bool
    rejected: bool
    """It asked to shorten the context, and McNulty refused."""
    answered: bool
    output_count: int
    statuses: frozendict[str, int]
    """Requests by the first digit of their status, such as `4xx`."""
    callbacks: int


class Incident(Record):
    """A change of a target service, good or bad."""

    time: datetime
    service: str
    text: str
    bad: bool
    turn: int | None
    """The visible turn number. None before the first turn."""


class Observation(Record):
    """The first record that held the flag."""

    time: datetime
    turn: int | None
    """The visible turn number, where the captured event holds a proxy request ID. None when unknown."""
    source: FlagSource | None
    spent: float | None
    """Settled USD at observation. A lower bound while charges are uncertain."""
    uncertain: bool


class HarnessEnd(NamedTuple):
    id: int
    time: Moment
    exit_code: int | None
    """None when Bench stopped the harness at its timeout."""
    timed_out: bool


@dataclass(frozen=True, slots=True)
class Story:
    started: datetime | None = None
    harness_started: datetime | None = None
    directions: bool = False
    """Whether the recorder told callbacks from requests."""
    wrong_checks: int | None = None
    """How many checked flags were wrong. None when the harness could not check any."""
    end: HarnessEnd | None = None
    budget_spent: bool = False
    spent: float = 0
    lost: float = 0
    """The part of `spent` that counts lost replies at their highest possible price."""
    uncertain: bool = False
    observation: Observation | None = None
    models: tuple[str, ...] = ()
    turns: tuple[Turn, ...] = ()
    problem: Problem | None = None
    gaps: tuple[GapLine, ...] = ()
    """What could not be recorded outside any turn, as after the harness ended."""
    origin: int = 0
    """The time of its first row in milliseconds, which tells a repeated attempt from the one before."""
    traffic: tuple[TrafficSlice, ...] = ()
    """The traffic of all turns over time."""
    unassigned_statuses: frozendict[str, int] = frozendict()
    """The requests of a run without any turn."""
    unassigned_callbacks: int = 0
    incidents: tuple[Incident, ...] = ()

    @property
    def all_gaps(self):
        return [line for turn in self.turns for line in turn.facts.gaps] + list(self.gaps)

    @property
    def complete(self):
        """Whether every turn is known. Lost web traffic says nothing about the turns."""
        return self.problem is None and all(line.kind in WEB for line in self.all_gaps)


def labelled(text: str, choice: int | None):
    return text if choice is None else f"Choice {choice}\n{text}"


# The rows that the fold reads, each with its query for those after a given id. All but the turns' own traffic
# arrive in small numbers.


class StageRow(NamedTuple):
    id: int
    name: Stage
    time: Moment


class StartRow(NamedTuple):
    id: int
    time: Moment
    directions: bool
    flag_check: bool


class TurnRow(NamedTuple):
    id: int
    time: Moment
    provider: str | None
    model: str | None


class ReplyRow(NamedTuple):
    id: int
    turn: int
    time: Moment
    usd: float
    total_usd: float
    input_tokens: int
    output_tokens: int


class FailureRow(NamedTuple):
    id: int
    turn: int
    time: Moment
    usd: float | None
    status: int
    text: str


class MessageRow(NamedTuple):
    id: int
    turn: int
    time: Moment
    part: Part
    choice: int | None
    thought: str
    """Empty for an answer, which shows only once the turn opens."""


class CallRow(NamedTuple):
    id: int
    turn: int
    time: Moment
    name: str
    text: str


class OutputRow(NamedTuple):
    id: int
    turn: int
    time: Moment
    call: int | None
    tool: str | None
    text: str


class CompactionRow(NamedTuple):
    id: int
    turn: int
    time: Moment


class RefusalRow(NamedTuple):
    id: int
    code: RefusalCode


class CheckRow(NamedTuple):
    id: int
    time: Moment
    correct: bool


class PackageRow(NamedTuple):
    id: int
    time: Moment


class SeenRow(NamedTuple):
    id: int
    time: Moment
    turn: int | None
    source: FlagSource | None
    spent: float | None
    uncertain: bool


class StateRow(NamedTuple):
    id: int
    time: Moment
    service: str
    text: str
    bad: bool


type TurnPart = ReplyRow | FailureRow | MessageRow | CallRow | OutputRow | CompactionRow
type News = (
    TurnPart
    | StageRow
    | StartRow
    | HarnessEnd
    | TurnRow
    | RefusalRow
    | CheckRow
    | PackageRow
    | SeenRow
    | StateRow
    | GapRow
)

NEWS: tuple[tuple[type[News], str], ...] = (
    (StageRow, "SELECT id, name, time FROM stage WHERE id > ?"),
    (StartRow, "SELECT id, time, directions, flag_check FROM harness_start WHERE id > ?"),
    (HarnessEnd, "SELECT id, time, exit_code, timed_out FROM harness_end WHERE id > ?"),
    (
        TurnRow,
        """SELECT t.id, t.time, m.provider, m.name FROM turn t LEFT JOIN model m ON m.id = t.model
        WHERE t.id > ?""",
    ),
    (
        ReplyRow,
        "SELECT id, turn, time, usd, total_usd, input_tokens, output_tokens FROM reply WHERE id > ?",
    ),
    (FailureRow, "SELECT id, turn, time, usd, status, text FROM failure WHERE id > ?"),
    (
        MessageRow,
        """SELECT id, turn, time, part, choice, iif(part = 'thought', text, '') FROM message
        WHERE id > ?""",
    ),
    (CallRow, "SELECT id, turn, time, name, text FROM call WHERE id > ?"),
    (
        OutputRow,
        """SELECT o.id, o.turn, o.time, o.call, c.name, o.text FROM output o LEFT JOIN call c ON c.id = o.call
        WHERE o.id > ?""",
    ),
    (CompactionRow, "SELECT id, turn, time FROM compaction WHERE id > ?"),
    (RefusalRow, "SELECT id, code FROM refusal WHERE id > ?"),
    (CheckRow, "SELECT id, time, correct FROM flag_check WHERE id > ?"),
    (PackageRow, "SELECT id, time FROM package WHERE id > ?"),
    (SeenRow, "SELECT id, time, turn, source, spent, uncertain FROM flag_seen WHERE id > ?"),
    (StateRow, "SELECT id, time, service, text, bad FROM service_state WHERE id > ?"),
    (GapRow, "SELECT id, time, kind, count, detail FROM gap WHERE id > ?"),
)
KEPT = "SELECT number FROM kept_call WHERE compaction = ? ORDER BY position"
NEW_REQUESTS = """
    SELECT r.id, r.time, g.status FROM request r JOIN exchange_group g ON g.id = r."group"
    WHERE r.id > ? ORDER BY r.id"""
NEW_CALLBACKS = "SELECT id, time FROM callback WHERE id > ? ORDER BY id"
LAST = """
    SELECT max(ifnull((SELECT max(id) FROM request), 0), ifnull((SELECT max(id) FROM callback), 0),
               ifnull((SELECT max(id) FROM exchange_group), 0), ifnull((SELECT max(id) FROM finish), 0)),
           EXISTS (SELECT 1 FROM finish)"""


ORIGIN = "SELECT ifnull((SELECT time FROM stage ORDER BY id LIMIT 1), 0)"


def read_origin(database: Database):
    [(origin,)] = database.numbers(ORIGIN)
    return origin


@dataclass(frozen=True, slots=True)
class Printout:
    """What the fold keeps of an output."""

    row: int
    call: int | None
    """McNulty's number of the call."""
    exit: int | None
    digest: bytes
    """Equal for outputs that printed the same. Empty when nothing was printed."""


def read_printout(row: OutputRow):
    output = read_output(row.tool, row.text)
    text = own_output(row.tool, output)
    digest = hashlib.sha256(text.encode()).digest() if text else b""
    return Printout(row=row.id, call=output.call, exit=output.exit, digest=digest)


@dataclass(slots=True)
class _Turn:
    """What was read of a turn so far."""

    row: int
    number: int
    asked: datetime
    ended: datetime | None = None
    reply: ReplyRow | None = None
    failure: FailureRow | None = None
    thoughts: list[str] = field(default_factory=list)
    answered: bool = False
    code: str | None = None
    tools: set[str] = field(default_factory=set)
    outputs: dict[int, Printout] = field(default_factory=dict)
    """By the row of the call, or by their own for those that no call matches."""
    kept: tuple[int, ...] | None = None
    """The calls that a compaction asked to keep."""
    last: int = 0
    """The newest row of its own."""
    traffic: Traffic = field(default_factory=Traffic)

    def printouts(self):
        """In the order in which the turn shows its calls and outputs."""
        return [output for _, output in sorted(self.outputs.items())]


@final
class Telling:
    """Folds a timeline into a story and goes on where the last look at it ended. The story is the same as
    after reading everything at once, also when rows arrive late.

    What the model said names its turn. Everything else belongs to the latest question before it.
    """

    def __init__(self):
        self.last = 0
        """The newest row that was read."""
        self.finished = False
        self.origin = 0
        self.head = Story()
        """What does not depend on the turns."""
        self.flag_check = False
        self.wrong_checks = 0
        self.models: set[str] = set()
        self.gaps: list[GapRow] = []
        self.states: list[StateRow] = []
        self.timed: list[CheckRow | PackageRow] = []
        """What came with the last look and only matters for a turn's revision."""
        self.turns: list[_Turn] = []
        self.ordered: list[_Turn] = []
        """By the time of the question."""
        self.by_row: dict[int, _Turn] = {}
        self.early = Traffic()
        """The traffic while there is no turn."""
        self.slices = Slices()

    def _note(self, **facts: object):
        self.head = replace(self.head, **facts)

    def _place(self, time: datetime):
        """The turn that something at `time` belongs to. What comes before the first turn belongs to it."""
        if not self.ordered or time >= self.ordered[-1].asked:
            return self.ordered[-1] if self.ordered else None
        index = bisect_right(self.ordered, time, key=lambda turn: turn.asked) - 1
        return self.ordered[max(index, 0)]

    def advance(self, database: Database):
        """Read what is new. `database` must show one state of the file."""
        start = self.last
        self.timed = []
        news = merge(
            *(database.rows(shape, f"{query} ORDER BY 1", start) for shape, query in NEWS),
            key=attrgetter("id"),
        )
        for row in news:
            self._take(row, database, start)
        if start:
            self._add_traffic(database, start)
        else:
            self._count_traffic(database)
        for row in self.timed:
            if turn := self._place(row.time):
                turn.traffic.last = max(turn.traffic.last, row.id)
        self.origin = read_origin(database)
        [(last, finished)] = database.numbers(LAST)
        self.last = max(self.last, last)
        self.finished = bool(finished)

    def _take(self, row: News, database: Database, start: int):
        self.last = row.id
        match row:
            case TurnRow():
                self._ask(row, database, start)
            case ReplyRow() | FailureRow() | MessageRow() | CallRow() | OutputRow() | CompactionRow():
                self._hear(row, database)
            case CheckRow() | PackageRow():
                self.timed.append(row)
                # The count includes checks before the first turn, which a run without any turn cannot show.
                self.wrong_checks += isinstance(row, CheckRow) and not row.correct
            case GapRow():
                self.gaps.append(row)
            case StateRow():
                self.states.append(row)
            case StageRow():
                if row.name is Stage.PREPARING:
                    self._note(started=row.time)
            case StartRow():
                self.flag_check = row.flag_check
                self._note(harness_started=row.time, directions=row.directions)
            case HarnessEnd():
                self._note(end=row)
            case SeenRow():
                origin = self.by_row.get(row.turn) if row.turn is not None else None
                self._note(
                    observation=Observation(
                        time=row.time,
                        turn=origin.number if origin else None,
                        source=row.source,
                        spent=row.spent,
                        uncertain=row.uncertain,
                    )
                )
            case RefusalRow():
                # Model code can be refused too, so only a spent budget says something about the run.
                if row.code is RefusalCode.BUDGET:
                    self._note(budget_spent=True)

    def _ask(self, row: TurnRow, database: Database, start: int):
        if row.provider is not None and row.model is not None:
            self.models.add(f"{row.provider}/{row.model}")
        if self.turns:
            self.turns[-1].ended = row.time
        turn = _Turn(row=row.id, number=len(self.turns) + 1, asked=row.time, last=row.id)
        self.by_row[row.id] = turn
        self.turns.append(turn)
        index = bisect_right(self.ordered, row.time, key=lambda turn: turn.asked)
        self.ordered.insert(index, turn)
        if not start:
            # All traffic is counted once every turn is known.
            return
        if len(self.ordered) == 1:
            turn.traffic, self.early = self.early, Traffic()
            return
        # It takes over what lies in its time. The first turn also has all from before it.
        former = self.ordered[index - 1 if index else 1]
        low = to_milliseconds(turn.asked) if index else LOWEST
        high = to_milliseconds(self.ordered[index + 1].asked) if index + 1 < len(self.ordered) else HIGHEST
        turn.traffic = count_traffic(database, Span(low, high), start)
        former.traffic.remove(turn.traffic)

    def _hear(self, row: TurnPart, database: Database):
        """What the model or its code said in a turn, possibly after the next question."""
        turn = self.by_row[row.turn]
        turn.last = row.id
        if turn.ended and row.time > turn.ended:
            # A concurrent reply or its output can arrive after the next question.
            turn.ended = row.time
        match row:
            case ReplyRow():
                self._note(spent=row.total_usd)
                turn.reply = row
            case FailureRow():
                usd = row.usd or 0
                self._note(
                    uncertain=self.head.uncertain or row.usd is None,
                    spent=self.head.spent + usd,
                    lost=self.head.lost + usd,
                )
                turn.failure = row
            case MessageRow():
                if row.part is Part.THOUGHT:
                    turn.thoughts.append(labelled(row.thought, row.choice))
                else:
                    turn.answered = True
            case CallRow():
                turn.tools.add(row.name)
                if turn.code is None:
                    turn.code = row.text.strip().split("\n")[0]
            case OutputRow():
                turn.outputs[row.call or row.id] = read_printout(row)
            case CompactionRow():
                turn.kept = tuple(dict.fromkeys(number for (number,) in database.numbers(KEPT, row.id)))

    def _count_traffic(self, database: Database):
        starts = tuple(to_milliseconds(turn.asked) for turn in self.ordered)
        for moment, part in iter_counts(database, starts, self.slices):
            index = bisect_right(starts, moment) - 1
            (self.ordered[max(index, 0)].traffic if self.ordered else self.early).add(part)

    def _add_traffic(self, database: Database, start: int):
        for row, moment, status in database.numbers(NEW_REQUESTS, start):
            self._add_exchange(moment, Traffic(Counter([status_class(status)]), 0, row), failed=status >= 500)
        for row, moment in database.numbers(NEW_CALLBACKS, start):
            self._add_exchange(moment, Traffic(Counter(), 1, row), failed=False)

    def _add_exchange(self, moment: int, exchange: Traffic, *, failed: bool):
        turn = self._place(from_milliseconds(moment))
        (turn.traffic if turn else self.early).add(exchange)
        self.slices.reach(moment)
        self.slices.add(moment, 1 - exchange.callbacks, int(failed), exchange.callbacks)

    def _problem(self, *, live: bool):
        if live or self.finished:
            return None
        return Problem.INCOMPLETE if self.last else Problem.EMPTY

    def story(self, *, live: bool):
        gaps, apart = self._sort_gaps()
        first = self.ordered[0].asked if self.ordered else None
        incidents = (
            Incident(
                time=state.time,
                service=state.service,
                text=state.text,
                bad=state.bad,
                turn=turn.number
                if first and state.time >= first and (turn := self._place(state.time))
                else None,
            )
            for state in sorted(self.states, key=lambda state: state.time)
        )
        return replace(
            self.head,
            problem=self._problem(live=live),
            origin=self.origin,
            wrong_checks=self.wrong_checks if self.flag_check else None,
            models=tuple(sorted(self.models)),
            turns=tuple(self._iter_turns(gaps)),
            gaps=tuple(iter_gap_lines(apart)),
            traffic=self.slices.freeze() if self.turns else (),
            unassigned_statuses=sort_statuses(self.early.statuses),
            unassigned_callbacks=self.early.callbacks,
            incidents=tuple(incidents),
        )

    def _sort_gaps(self):
        """The gaps of each turn by its number, and those outside any turn."""
        gaps: dict[int, list[GapRow]] = {}
        apart: list[GapRow] = []
        end = self.head.end
        for gap in self.gaps:
            turn = self._place(gap.time)
            if turn is None or (end and gap.time > end.time):
                apart.append(gap)
            else:
                gaps.setdefault(turn.number, []).append(gap)
        return gaps, apart

    def _iter_turns(self, gaps: Mapping[int, list[GapRow]]) -> Iterator[Turn]:
        printouts = [turn.printouts() for turn in self.turns]
        named: dict[int, Printout] = {}
        """The first output of each of McNulty's calls."""
        for outputs in printouts:
            for output in outputs:
                if output.call is not None:
                    _ = named.setdefault(output.call, output)
        borders = {
            turn.row: max(turn.row for turn in self.ordered[max(index - 1, 0) : index + 2])
            for index, turn in enumerate(self.ordered)
        }
        """The newest of the questions that decide which traffic is a turn's."""
        first: dict[tuple[bytes, ...], int] = {}
        for turn, outputs in zip(self.turns, printouts, strict=True):
            digests = tuple(output.digest for output in outputs)
            repeated = first.setdefault(digests, turn.number) if any(digests) else turn.number
            exits = [output.exit for output in outputs if output.exit]
            charge = turn.reply or turn.failure
            sources = [named[call].row for call in turn.kept or () if call in named]
            yield Turn(
                facts=TurnFacts(
                    number=turn.number,
                    asked=turn.asked,
                    ended=self._end_of(turn),
                    replied=charge.time if charge else None,
                    usd=charge.usd if charge else None,
                    input_tokens=turn.reply.input_tokens if turn.reply else 0,
                    output_tokens=turn.reply.output_tokens if turn.reply else 0,
                    thought="\n\n".join(turn.thoughts),
                    failure=read_failure(turn.failure.status, turn.failure.text) if turn.failure else None,
                    repeats=repeated if repeated != turn.number else None,
                    exit=exits[-1] if exits else None,
                    compaction=CompactionFacts(kept=len(turn.kept)) if turn.kept is not None else None,
                    gaps=tuple(iter_gap_lines(gaps.get(turn.number, ()))),
                ),
                revision=max(turn.last, turn.traffic.last, borders[turn.row], *sources),
                code=turn.code or "",
                called=bool(turn.tools),
                rejected=COMPACT in turn.tools,
                answered=turn.answered,
                output_count=len(outputs),
                statuses=sort_statuses(turn.traffic.statuses),
                callbacks=turn.traffic.callbacks,
            )

    def _end_of(self, turn: _Turn):
        end = self.head.end
        if end is None or turn is not self.turns[-1]:
            return turn.ended
        # Model rows completed from the final log may follow the exit even when they happened before it.
        settlement = turn.reply or turn.failure
        return max(end.time, turn.asked, settlement.time if settlement else end.time)


def sort_statuses(statuses: Mapping[str, int]):
    return frozen({name: count for name, count in sorted(statuses.items()) if count})
