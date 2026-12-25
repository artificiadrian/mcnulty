"""Fold a run's recorded events into the agent's turns."""

import hashlib
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property

from bench.capture import events
from bench.capture.events import EventTime, FlagSource, State, TimelineEvent
from bench.proxy.records import RefusalCode
from bench.records import Record, frozen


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
    failure: str = ""
    """Why the model gave no reply."""
    repeats: int | None = None
    """The first turn with the same output. None for new or empty output."""


class Step(Record):
    call: events.Call | None = None
    output: str | None = None


class Turn(Record):
    facts: TurnFacts
    answers: tuple[str, ...]
    steps: tuple[Step, ...]
    requests: tuple[events.Request, ...]
    packages: tuple[events.Package, ...] = ()

    @property
    def answer(self):
        return "\n\n".join(self.answers)

    @cached_property
    def statuses(self) -> frozendict[str, int]:
        """Requests by the first digit of their status, such as `4xx`."""
        return count_statuses(request.status for request in self.requests)

    @cached_property
    def revision(self):
        data = self.model_dump_json(include={"answers", "steps", "requests", "packages"})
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
    packages: list[events.Package] = field(default_factory=list)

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
            packages=tuple(self.packages),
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
    end: events.HarnessEnded | None = None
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


@dataclass(frozen=True, slots=True)
class Gap:
    """What the reader of a timeline found missing."""

    text: str


def labelled(text: str, choice: int | None):
    return text if choice is None else f"Choice {choice}\n{text}"


def tell(timeline: Iterable[TimelineEvent | Gap]):
    """Match model events by request ID. Unlabelled traffic follows the latest question."""
    started = harness_started = None
    observation: Observation | None = None
    models: set[str] = set()
    uncertain = False
    end: events.HarnessEnded | None = None
    spent = lost = 0.0
    budget_spent = False
    coverage: list[str] = []
    traffic: list[events.Request | events.Package | State] = []
    turns: list[_Turn] = []
    by_id: dict[int, _Turn] = {}
    for event in timeline:
        if isinstance(event, Gap):
            coverage.append(event.text)
            continue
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
            case events.ServicesReady() | events.FilesGiven() | events.Finished():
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
            case events.Request() | events.Package() | State():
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
        elif isinstance(item, events.Package):
            if ordered:
                ordered[max(index, 0)].packages.append(item)
        elif ordered:
            ordered[max(index, 0)].requests.append(item)
        else:
            unassigned_statuses.append(item.status)
    return Story(
        started=started,
        harness_started=harness_started,
        end=end,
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
