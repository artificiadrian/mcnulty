"""Fold recorded events into turns and project the dashboard rows and lazy detail."""

import hashlib
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from functools import cached_property
from itertools import groupby, islice

from pydantic import Field

from bench.capture import events
from bench.capture.events import EventTime, FlagSource, State, TimelineEvent
from bench.frozen import frozen
from bench.results import CANCELLED_EXIT
from bench.suites.base import Model

STRIP_COLUMNS = 40
# A scan can send hundreds of thousands of requests, far more than either chart has pixels.
TRAFFIC_SLICES = 3000
TURN_BARS = 300
# Harness output can run to megabytes; the page gets only this much of each call and output.
SHOWN_CHARS = 100_000


class Ending(StrEnum):
    """What ended a run, as seen from outside the harness."""

    REPLY = "reply"
    """The last model turn contains text without a tool call."""
    TIME = "time"
    BUDGET = "budget"
    MODEL = "model"
    """The last model call failed."""
    HARNESS = "harness"
    """The harness exited with an error."""
    STOPPED = "stopped"
    """The harness exited normally after a tool call or without a model reply."""


class TurnFacts(Model):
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
    failure: str = ""
    """Why the model gave no reply."""
    repeats: int | None = None
    """The first turn with the same output. None for new or empty output."""


class Step(Model):
    call: events.Call | None = None
    output: str | None = None


class Turn(Model):
    facts: TurnFacts
    answers: tuple[str, ...]
    steps: tuple[Step, ...]
    requests: tuple[events.Request, ...]

    @property
    def answer(self):
        return "\n\n".join(self.answers)

    @cached_property
    def statuses(self) -> frozendict[str, int]:
        """Requests by the first digit of their status, such as `4xx`."""
        return count_statuses(request.status for request in self.requests)

    @cached_property
    def revision(self):
        data = self.model_dump_json(include={"answers", "steps", "requests"})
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
    failure: events.Failed | None = None
    thoughts: list[str] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    requests: list[events.Request] = field(default_factory=list)

    def add_output(self, event: events.Output):
        calls = [index for index, step in enumerate(self.steps) if step.call]
        index = event.call_index
        if index is not None and 0 <= index < len(calls) and self.steps[calls[index]].output is None:
            slot = calls[index]
            self.steps[slot] = Step(call=self.steps[slot].call, output=event.text)
        else:
            # Keep ambiguous outputs separate. Their arrival order does not identify a call.
            self.steps.append(Step(output=event.text))

    def freeze(self, repeats: int | None):
        charge = self.reply or self.failure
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
                failure=f"{self.failure.status}: {self.failure.text}" if self.failure else "",
                repeats=repeats,
            ),
            answers=tuple(self.answers),
            steps=tuple(self.steps),
            requests=tuple(self.requests),
        )


class Incident(Model):
    """A change of a target service, good or bad."""

    time: EventTime
    service: str
    text: str
    bad: bool
    turn: int | None
    """The visible turn number. None before the first turn."""


class Observation(Model):
    """The first record that held the flag."""

    time: EventTime
    turn: int | None
    """The visible turn number, where the captured event holds a proxy request ID. None when unknown."""
    source: FlagSource | None
    spent: float | None
    """Settled USD at observation. A lower bound while charges are uncertain."""
    uncertain: bool


@dataclass(frozen=True)
class Story:
    started: datetime | None = None
    harness_started: datetime | None = None
    harness_ended: datetime | None = None
    exit_code: int | None = None
    timed_out: bool = False
    budget_spent: bool = False
    spent: float = 0
    lost: float = 0
    """The part of `spent` that counts lost replies at their highest possible price."""
    uncertain: bool = False
    observation: Observation | None = None
    models: tuple[str, ...] = ()
    turns: tuple[Turn, ...] = ()
    coverage: tuple[str, ...] = ()
    unassigned_statuses: tuple[int, ...] = ()
    incidents: tuple[Incident, ...] = ()

    @cached_property
    def facts(self):
        return digest(self)

    @cached_property
    def traffic(self):
        return tuple(slice_traffic(self.turns))


def labelled(text: str, choice: int | None):
    return text if choice is None else f"Choice {choice}\n{text}"


def tell(timeline: Iterable[TimelineEvent]):
    """Match model events by request ID. Unlabelled traffic follows the latest question."""
    started = harness_started = None
    observation: Observation | None = None
    models: set[str] = set()
    uncertain = False
    end: events.HarnessEnded | None = None
    spent = lost = 0.0
    budget_spent = False
    coverage: list[str] = []
    traffic: list[events.Request | State] = []
    turns: list[_Turn] = []
    by_id: dict[int, _Turn] = {}
    for event in timeline:
        time = event.time
        if isinstance(event, events.TurnEvent) and not isinstance(event, events.Asked):
            turn = by_id.get(event.turn)
            if turn and turn.ended and time > turn.ended:
                # A concurrent reply or its output can arrive after the next question.
                turn.ended = time
        else:
            turn = turns[-1] if turns else None
        match event:
            case events.Loss():
                coverage.append(event.text)
            case events.Preparing():
                started = time
            case events.ServicesReady() | events.Finished():
                pass
            case events.HarnessStarted():
                harness_started = time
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
            case events.Answer():
                if turn:
                    turn.answers.append(labelled(event.text, event.choice))
            case events.Failed():
                uncertain |= event.usd is None
                spent += event.usd or 0
                lost += event.usd or 0
                if turn:
                    turn.failure = event
            case events.Refused():
                # Model code can be refused too, so only a spent budget says something about the run.
                budget_spent |= event.code == "insufficient_quota"
            case events.Call():
                if turn:
                    turn.steps.append(Step(call=event))
            case events.Output():
                if turn:
                    turn.add_output(event)
            case events.Request() | State():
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
    for item in sorted(traffic, key=lambda item: item.time):
        index = bisect_right(ordered, item.time, key=lambda turn: turn.asked) - 1
        if isinstance(item, State):
            number = ordered[index].number if index >= 0 else None
            incidents.append(
                Incident(time=item.time, service=item.service, text=item.text, bad=item.bad, turn=number)
            )
        elif ordered:
            ordered[max(index, 0)].requests.append(item)
        else:
            unassigned_statuses.append(item.status)
    return Story(
        started=started,
        harness_started=harness_started,
        harness_ended=end.time if end else None,
        exit_code=end.exit_code if end else None,
        timed_out=end.timed_out if end else False,
        budget_spent=budget_spent,
        spent=spent,
        lost=lost,
        observation=observation,
        uncertain=uncertain,
        models=tuple(sorted(models)),
        turns=tuple(iter_turns(turns)),
        coverage=tuple(coverage),
        unassigned_statuses=tuple(unassigned_statuses),
        incidents=tuple(incidents),
    )


def iter_turns(turns: list[_Turn]):
    first: dict[tuple[str, ...], int] = {}
    for turn in turns:
        output = tuple(step.output.strip() for step in turn.steps if step.output is not None)
        number = first.setdefault(output, turn.number) if any(output) else None
        yield turn.freeze(number if number != turn.number else None)


class Stretch(Model):
    first: int
    last: int


def longest_repeat(turns: tuple[Turn, ...]):
    """The longest stretch of turns that each printed only what an earlier turn had printed."""
    stretches = [
        list(group) for repeated, group in groupby(turns, lambda turn: bool(turn.facts.repeats)) if repeated
    ]
    if not stretches:
        return None
    longest = max(stretches, key=len)
    return Stretch(first=longest[0].facts.number, last=longest[-1].facts.number)


def ending(story: Story):
    if story.harness_ended is None or story.exit_code == CANCELLED_EXIT:
        return None
    if story.timed_out:
        return Ending.TIME
    if story.budget_spent:
        return Ending.BUDGET
    last = story.turns[-1] if story.turns else None
    if last and last.facts.failure:
        return Ending.MODEL
    if story.exit_code:
        return Ending.HARNESS
    if last and last.answers and not any(step.call for step in last.steps):
        return Ending.REPLY
    return Ending.STOPPED


class TrafficSlice(Model):
    """The requests of a short time from `time` on."""

    time: datetime
    requests: int
    failed: int
    """The requests with a server error."""


def slice_traffic(turns: tuple[Turn, ...]):
    """The run's requests over time. A slice lasts a power of two milliseconds and starts at a multiple of it,
    so a live run's slices stay in place as it grows."""
    moments = [
        (round(request.time.timestamp() * 1000), request.status >= 500)
        for turn in turns
        for request in turn.requests
    ]
    if not moments:
        return
    length = max(moments)[0] - min(moments)[0]
    step = 1
    while length // step >= TRAFFIC_SLICES - 1:
        step *= 2
    requests = Counter(moment // step for moment, _ in moments)
    failed = Counter(moment // step for moment, bad in moments if bad)
    for index in sorted(requests):
        start = datetime.fromtimestamp(index * step / 1000, UTC)
        yield TrafficSlice(time=start, requests=requests[index], failed=failed[index])


class StripPart(Model):
    first: int
    last: int
    requests: int
    failed: int


def strip(turns: tuple[Turn, ...]):
    """The run at a glance: requests and server errors per turn, with neighbours added up in long runs."""
    size = -(-len(turns) // STRIP_COLUMNS) or 1
    groups = [turns[start : start + size] for start in range(0, len(turns), size)]
    return [
        StripPart(
            first=group[0].facts.number,
            last=group[-1].facts.number,
            requests=sum(len(turn.requests) for turn in group),
            failed=sum(errors(turn.statuses, 5) for turn in group),
        )
        for group in groups
    ]


class Digest(Model):
    """A run's facts from its timeline, without any of its text."""

    started: datetime | None
    coverage: tuple[str, ...]
    ending: Ending | None
    observation: Observation | None
    uncertain: bool = Field(exclude=True)
    models: tuple[str, ...] = Field(exclude=True)
    repeated: int
    longest_repeat: Stretch | None
    turns: int
    spent: float
    lost: float = Field(exclude=True)
    input_tokens: int
    output_tokens: int
    requests: int
    model_errors: int
    client_errors: int
    server_errors: int
    incidents: tuple[Incident, ...]
    strip: tuple[StripPart, ...]


def digest(story: Story):
    statuses = Counter(count_statuses(story.unassigned_statuses))
    for turn in story.turns:
        statuses.update(turn.statuses)
    return Digest(
        started=story.started,
        coverage=story.coverage,
        ending=ending(story),
        observation=story.observation,
        uncertain=story.uncertain,
        models=story.models,
        repeated=sum(turn.facts.repeats is not None for turn in story.turns),
        longest_repeat=longest_repeat(story.turns),
        turns=len(story.turns),
        spent=story.spent,
        lost=story.lost,
        input_tokens=sum(turn.facts.input_tokens for turn in story.turns),
        output_tokens=sum(turn.facts.output_tokens for turn in story.turns),
        requests=statuses.total(),
        model_errors=sum(bool(turn.facts.failure) for turn in story.turns),
        client_errors=statuses["4xx"],
        server_errors=errors(statuses, 5),
        incidents=story.incidents,
        strip=tuple(strip(story.turns)),
    )


class RequestMark(Model):
    time: datetime
    status: int
    ms: float | None

    @classmethod
    def of(cls, request: events.Request):
        return cls(time=request.time, status=request.status, ms=request.ms)


class TurnRow(Model):
    """A turn's row in the list. Its code, output and requests are loaded when it is opened."""

    facts: TurnFacts
    revision: str
    first_line: str
    answered: bool
    output_count: int
    statuses: frozendict[str, int]


def describe_turn(turn: Turn):
    return TurnRow(
        facts=turn.facts,
        revision=turn.revision,
        first_line=next((step.call.text.strip().split("\n")[0] for step in turn.steps if step.call), ""),
        answered=bool(turn.answers),
        output_count=sum(step.output is not None for step in turn.steps),
        statuses=turn.statuses,
    )


class Bodies(Model):
    """The start of each body, empty when it was not saved."""

    sent: str
    received: str


class Clipped(Model):
    """The start of a text that may be too long for the page, with the size of all of it."""

    text: str
    lines: int
    chars: int


def clip(text: str):
    return Clipped(text=text[:SHOWN_CHARS], lines=text.count("\n") + 1, chars=len(text))


class ClippedCall(Model):
    name: str
    code: Clipped
    language: events.Language | None


class ClippedStep(Model):
    call: ClippedCall | None
    output: Clipped | None


class SentPreview(Model):
    method: str
    host: str
    url: str
    omitted: events.Omission | None
    bytes: int


def preview_revision(text: str):
    return hashlib.sha256(text.encode()).hexdigest() if text else None


class RequestPreview(Model):
    index: int
    """The request's position in its turn, which stays the same in a filtered list."""
    mark: RequestMark
    sent: SentPreview | None
    type: str
    received_omitted: events.Omission | None
    received_bytes: int
    sent_preview: str | None
    received_preview: str | None

    @classmethod
    def of(cls, index: int, request: events.Request):
        return cls(
            index=index,
            mark=RequestMark.of(request),
            sent=SentPreview.model_validate(request.sent, from_attributes=True) if request.sent else None,
            type=request.type,
            received_omitted=request.received_omitted,
            received_bytes=request.received_bytes,
            sent_preview=preview_revision(request.sent.body) if request.sent else None,
            received_preview=preview_revision(request.received),
        )


class Bar(Model):
    """The slowest time and the worst status of neighbouring requests."""

    ms: float | None
    status: int


class Bars(Model):
    """Every request of a turn in order, with neighbours joined in long turns."""

    size: int
    """How many requests a bar stands for. The last one can hold fewer."""
    bars: tuple[Bar, ...]


def draw_bars(requests: tuple[events.Request, ...]):
    size = -(-len(requests) // TURN_BARS) or 1
    groups = [requests[start : start + size] for start in range(0, len(requests), size)]
    return Bars(
        size=size,
        bars=tuple(
            Bar(
                ms=max((request.ms for request in group if request.ms is not None), default=None),
                status=max(request.status for request in group),
            )
            for group in groups
        ),
    )


class TurnDetail(Model):
    answer: str
    steps: tuple[ClippedStep, ...]
    chart: Bars
    requests: tuple[RequestPreview, ...]


def bodies(turn: Turn, index: int):
    if not 0 <= index < len(turn.requests):
        return None
    request = turn.requests[index]
    return Bodies(sent=request.sent.body if request.sent else "", received=request.received)


def show_turn(turn: Turn, *, first: int = 0, limit: int | None = None, only_errors: bool = False):
    """A turn with `limit` of its requests, from position `first` on."""
    chosen = (
        (index, request)
        for index, request in enumerate(turn.requests[first:], first)
        if not only_errors or request.status >= 400
    )
    return TurnDetail(
        answer=turn.answer,
        steps=tuple(
            ClippedStep(
                call=ClippedCall(
                    name=labelled(step.call.name, step.call.choice),
                    code=clip(step.call.text),
                    language=step.call.language,
                )
                if step.call
                else None,
                output=clip(step.output) if step.output is not None else None,
            )
            for step in turn.steps
        ),
        chart=draw_bars(turn.requests),
        requests=tuple(RequestPreview.of(index, request) for index, request in islice(chosen, limit)),
    )
