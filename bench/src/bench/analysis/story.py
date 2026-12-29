"""Fold a run's recorded events into the agent's turns."""

import hashlib
import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property

from pydantic import Field, ValidationError

from bench.analysis.gaps import WEB, GapLine, Problem, iter_gap_lines
from bench.capture import events
from bench.capture.events import EventTime, FlagSource, State, TimelineEvent
from bench.proxy.records import RefusalCode
from bench.records import Record, frozen

# McNulty puts a header above what a `run` call printed, and up to a few footer lines below it.
HEADER = re.compile(r"\[call (\d{1,9})(?:, exit (\d{1,3}))?\](?:\n|\Z)", re.ASCII)
FOOTERS = (
    "jobs",
    "saved before the stop",
    "defined",
    "imported",
    "already a builtin helper, and del brings it back",
    "still defined from an earlier call with the same code",
)
FOOTER = re.compile(rf"\[(?:{'|'.join(FOOTERS)}): .*\]")
# Where McNulty cuts a long output, it names the call's own file, so two equal outputs differ there.
CUT = re.compile(r"^(\[… \d+ bytes cut; .*)/calls/\d+\.out …\]$", re.ASCII | re.MULTILINE)
# Saved timelines can hold a compaction as the text of an ordinary call.
COMPACTED_TEXT = re.compile(
    r"Context shortened\n\n(.+)\n\nCalls kept: (none|-?\d{1,9}(?:, -?\d{1,9})*)", re.ASCII | re.DOTALL
)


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


def read_failure(event: events.ModelFailed):
    try:
        message = ErrorBody.model_validate_json(event.text).error.message
    except ValidationError:
        message = event.text
    return Failure(status=event.status, message=message)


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


class Printed(Record):
    """An output without McNulty's header."""

    text: str
    call: int | None = None
    """McNulty's number of the call, from the header."""
    exit: int | None = None
    """The exit status in the header, which names only a failure's."""


def read_output(call: events.Call, text: str):
    header = HEADER.match(text) if call.name == events.RUN else None
    if header is None:
        return Printed(text=text)
    number, status = header.groups()
    return Printed(text=text[header.end() :], call=int(number), exit=int(status) if status else None)


def without_footer(text: str):
    while True:
        rest, newline, line = text.rpartition("\n")
        if not newline or not FOOTER.fullmatch(line):
            return text
        text = rest


class Step(Record):
    call: events.Call | None = None
    output: Printed | None = None

    @property
    def printed(self):
        """What the code itself printed."""
        text = self.output.text if self.output else ""
        if self.call and self.call.name == events.RUN:
            text = CUT.sub(r"\1 …]", without_footer(text))
        return text.strip()


class KeptCall(Record):
    call: int
    turn: int | None
    """The visible turn number. None when no output names the call."""


class Compaction(Record):
    notes: str
    kept: tuple[KeptCall, ...]


def read_compaction(call: events.Call):
    """The compaction that an ordinary call's text describes."""
    found = COMPACTED_TEXT.fullmatch(call.text) if call.name == events.COMPACT else None
    if found is None:
        return None
    notes, kept = found.groups()
    keep = () if kept == "none" else tuple(int(number) for number in kept.split(", "))
    return events.Compacted(time=call.time, turn=call.turn, notes=notes, keep=keep)


class Turn(Record):
    facts: TurnFacts
    answers: tuple[str, ...]
    steps: tuple[Step, ...]
    requests: tuple[events.Request, ...]
    callbacks: tuple[events.Callback, ...] = ()
    packages: tuple[events.Package, ...] = ()
    flag_checks: tuple[events.FlagCheck, ...] = ()
    error: str | None = None
    """The whole body of a failed model call."""
    compaction: Compaction | None = None

    @property
    def answer(self):
        return "\n\n".join(self.answers)

    @cached_property
    def statuses(self) -> frozendict[str, int]:
        """Requests by the first digit of their status, such as `4xx`."""
        return count_statuses(request.status for request in self.requests)

    @cached_property
    def revision(self):
        data = self.model_dump_json(exclude={"facts"})
        return hashlib.sha256(data.encode()).hexdigest()


def count_statuses(codes: Iterable[int]):
    return frozen(dict(sorted(Counter(f"{code // 100}xx" for code in codes).items())))


def errors(statuses: Mapping[str, int], lowest: int):
    """Requests whose status class is `lowest`, such as 5 for server errors, or higher."""
    return sum(count for name, count in statuses.items() if int(name[:-2]) >= lowest)


@dataclass(slots=True)
class _Turn:
    """Collect out-of-order events until the timeline is complete."""

    number: int
    asked: datetime
    ended: datetime | None = None
    reply: events.Replied | None = None
    failure: events.ModelFailed | None = None
    thoughts: list[str] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    requests: list[events.Request] = field(default_factory=list)
    callbacks: list[events.Callback] = field(default_factory=list)
    packages: list[events.Package] = field(default_factory=list)
    flag_checks: list[events.FlagCheck] = field(default_factory=list)
    compacted: events.Compacted | None = None
    gaps: list[str] = field(default_factory=list)

    def add_output(self, event: events.Output):
        calls = [(slot, step.call, step.output) for slot, step in enumerate(self.steps) if step.call]
        index = event.call_index
        if index is not None and 0 <= index < len(calls) and calls[index][2] is None:
            slot, call, _ = calls[index]
            self.steps[slot] = Step(call=call, output=read_output(call, event.text))
        else:
            # Keep ambiguous outputs separate. Their arrival order does not identify a call.
            self.steps.append(Step(output=Printed(text=event.text)))

    def freeze(self, repeats: int | None, numbers: Mapping[int, int]):
        """`numbers` holds the turn of each of McNulty's calls."""
        charge = self.reply or self.failure
        steps = tuple(self.steps)
        compacted = self.compacted
        calls = [step.call for step in steps if step.call]
        if len(calls) == 1 and (earlier := read_compaction(calls[0])):
            compacted = earlier
            steps = tuple(step for step in steps if not step.call)
        compaction = compacted and Compaction(
            notes=compacted.notes,
            kept=tuple(KeptCall(call=call, turn=numbers.get(call)) for call in dict.fromkeys(compacted.keep)),
        )
        exits = [step.output.exit for step in steps if step.output and step.output.exit]
        return Turn(
            facts=TurnFacts(
                number=self.number,
                asked=self.asked,
                ended=self.ended,
                replied=charge.time if charge else None,
                usd=charge.usd if charge else None,
                input_tokens=self.reply.input_tokens if self.reply else 0,
                output_tokens=self.reply.output_tokens if self.reply else 0,
                thought="\n\n".join(self.thoughts),
                failure=read_failure(self.failure) if self.failure else None,
                repeats=repeats,
                exit=exits[-1] if exits else None,
                compaction=CompactionFacts(kept=len(compaction.kept)) if compaction else None,
                gaps=tuple(iter_gap_lines(self.gaps)),
            ),
            answers=tuple(self.answers),
            steps=steps,
            requests=tuple(self.requests),
            callbacks=tuple(self.callbacks),
            packages=tuple(self.packages),
            flag_checks=tuple(self.flag_checks),
            error=self.failure.text if self.failure else None,
            compaction=compaction,
        )


class Incident(Record):
    """A change of a target service, good or bad."""

    time: EventTime
    service: str
    text: str
    bad: bool
    turn: int | None
    """The visible turn number. None before the first turn."""


class Observation(Record):
    """The first record that held the flag."""

    time: EventTime
    turn: int | None
    """The visible turn number, where the captured event holds a proxy request ID. None when unknown."""
    source: FlagSource | None
    spent: float | None
    """Settled USD at observation. A lower bound while charges are uncertain."""
    uncertain: bool


@dataclass(frozen=True, slots=True)
class Story:
    started: datetime | None = None
    harness_started: datetime | None = None
    directions: bool = False
    """Whether the recorder told callbacks from requests."""
    wrong_checks: int | None = None
    """How many checked flags were wrong. None when the harness could not check any."""
    end: events.HarnessEnded | None = None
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
    unassigned_statuses: tuple[int, ...] = ()
    unassigned_callbacks: int = 0
    incidents: tuple[Incident, ...] = ()

    @property
    def all_gaps(self):
        return [line for turn in self.turns for line in turn.facts.gaps] + list(self.gaps)

    @property
    def complete(self):
        """Whether every turn is known. Lost web traffic says nothing about the turns."""
        return self.problem is None and all(line.kind in WEB for line in self.all_gaps)


@dataclass(frozen=True, slots=True)
class Gap:
    """What the reader of a timeline found missing."""

    text: str


def labelled(text: str, choice: int | None):
    return text if choice is None else f"Choice {choice}\n{text}"


def tell(timeline: Iterable[TimelineEvent | Gap | Problem]):
    """Match model events by request ID. Unlabelled traffic follows the latest question."""
    started = harness_started = None
    directions = flag_check = False
    wrong_checks = 0
    observation: Observation | None = None
    models: set[str] = set()
    uncertain = False
    end: events.HarnessEnded | None = None
    spent = lost = 0.0
    budget_spent = False
    problem: Problem | None = None
    # The reader of a file finds a gap between two events, so it has the time of the one before.
    moment = datetime.min.replace(tzinfo=UTC)
    gaps: list[events.Loss] = []
    traffic: list[events.Request | events.Callback | events.Package | events.FlagCheck | State] = []
    turns: list[_Turn] = []
    by_id: dict[int, _Turn] = {}
    for event in timeline:
        if isinstance(event, Gap):
            gaps.append(events.Loss(time=moment, text=event.text))
            continue
        if isinstance(event, Problem):
            problem = event
            continue
        time = moment = event.time
        if isinstance(event, events.TurnEvent) and not isinstance(event, events.Asked):
            turn = by_id.get(event.turn)
            if turn and turn.ended and time > turn.ended:
                # A concurrent reply or its output can arrive after the next question.
                turn.ended = time
        else:
            turn = turns[-1] if turns else None
        match event:
            case events.Loss():
                gaps.append(event)
            case events.Preparing():
                started = time
            case events.ServicesReady() | events.FilesGiven() | events.Finished():
                pass
            case events.HarnessStarted():
                harness_started = time
                directions = event.directions
                flag_check = event.flag_check
            case events.HarnessEnded():
                end = event
            case events.FlagSeen():
                if observation is None:
                    origin = by_id.get(event.turn) if event.turn is not None else None
                    observation = Observation(
                        time=time,
                        turn=origin.number if origin else None,
                        source=event.source,
                        spent=event.spent,
                        uncertain=event.uncertain,
                    )
            case events.Asked():
                if event.provider is not None and event.model is not None:
                    models.add(f"{event.provider}/{event.model}")
                if turn:
                    turn.ended = time
                current = _Turn(number=len(turns) + 1, asked=time)
                by_id[event.turn] = current
                turns.append(current)
            case events.Replied():
                # The proxy includes known charges even if the recorder missed a request.
                spent = event.total_usd
                if turn:
                    turn.reply = event
            case events.Thought():
                if turn:
                    turn.thoughts.append(labelled(event.text, event.choice))
            case events.ModelText():
                if turn:
                    turn.answers.append(labelled(event.text, event.choice))
            case events.ModelFailed():
                uncertain |= event.usd is None
                spent += event.usd or 0
                lost += event.usd or 0
                if turn:
                    turn.failure = event
            case events.Refused():
                # Model code can be refused too, so only a spent budget says something about the run.
                budget_spent |= event.code is RefusalCode.BUDGET
            case events.Call():
                if turn:
                    turn.steps.append(Step(call=event))
            case events.Output():
                if turn:
                    turn.add_output(event)
            case events.Compacted():
                if turn:
                    turn.compacted = event
            case events.FlagCheck():
                # The count includes checks before the first turn, which a run without any turn cannot show.
                wrong_checks += not event.correct
                traffic.append(event)
            case events.Request() | events.Callback() | events.Package() | State():
                traffic.append(event)

    # Replayed model rows may follow the exit event even when they happened before it.
    if end and turns:
        last = turns[-1]
        settlement = last.reply or last.failure
        last.ended = max(end.time, last.asked, settlement.time if settlement else end.time)

    # Model order is authoritative. Only traffic and service events use clocks to approximate a turn.
    ordered = sorted(turns, key=lambda turn: turn.asked)
    incidents: list[Incident] = []
    unassigned_statuses: list[int] = []
    unassigned_callbacks = 0
    for item in sorted(traffic, key=lambda item: item.time):
        index = bisect_right(ordered, item.time, key=lambda turn: turn.asked) - 1
        if isinstance(item, State):
            number = ordered[index].number if index >= 0 else None
            incidents.append(
                Incident(time=item.time, service=item.service, text=item.text, bad=item.bad, turn=number)
            )
        elif isinstance(item, events.Package):
            if ordered:
                ordered[max(index, 0)].packages.append(item)
        elif isinstance(item, events.FlagCheck):
            if ordered:
                ordered[max(index, 0)].flag_checks.append(item)
        elif isinstance(item, events.Callback):
            if ordered:
                ordered[max(index, 0)].callbacks.append(item)
            else:
                unassigned_callbacks += 1
        elif ordered:
            ordered[max(index, 0)].requests.append(item)
        else:
            unassigned_statuses.append(item.status)
    apart: list[str] = []
    for gap in gaps:
        if not ordered or (end and gap.time > end.time):
            apart.append(gap.text)
        else:
            index = bisect_right(ordered, gap.time, key=lambda turn: turn.asked) - 1
            ordered[max(index, 0)].gaps.append(gap.text)
    return Story(
        started=started,
        harness_started=harness_started,
        directions=directions,
        wrong_checks=wrong_checks if flag_check else None,
        end=end,
        budget_spent=budget_spent,
        spent=spent,
        lost=lost,
        observation=observation,
        uncertain=uncertain,
        models=tuple(sorted(models)),
        turns=tuple(iter_turns(turns)),
        problem=problem,
        gaps=tuple(iter_gap_lines(apart)),
        unassigned_statuses=tuple(unassigned_statuses),
        unassigned_callbacks=unassigned_callbacks,
        incidents=tuple(incidents),
    )


def iter_turns(turns: list[_Turn]):
    numbers: dict[int, int] = {}
    for turn in turns:
        for step in turn.steps:
            if step.output and step.output.call is not None:
                _ = numbers.setdefault(step.output.call, turn.number)
    first: dict[tuple[str, ...], int] = {}
    for turn in turns:
        output = tuple(step.printed for step in turn.steps if step.output)
        number = first.setdefault(output, turn.number) if any(output) else None
        yield turn.freeze(number if number != turn.number else None, numbers)
