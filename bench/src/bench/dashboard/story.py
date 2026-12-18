"""Fold recorded events into turns and project the dashboard rows and lazy detail."""

import hashlib
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from functools import cached_property
from itertools import groupby
from typing import Literal

from pydantic import BaseModel, Field

from bench.capture import events
from bench.capture.events import Kind, State, TimelineEvent
from bench.results import CANCELLED_EXIT
from bench.suites.base import Model

STRIP_COLUMNS = 40
# Harness output can run to megabytes; the page gets only this much of each call and output.
SHOWN_CHARS = 100_000


class Ending(StrEnum):
    """What ended a run, as seen from outside the harness."""

    REPLY = "reply"
    """The agent gave a final reply."""
    TIME = "time"
    BUDGET = "budget"
    MODEL = "model"
    """The last model call failed."""
    HARNESS = "harness"
    """The harness exited with an error."""
    STOPPED = "stopped"
    """The harness exited normally without a final reply, such as at a limit of its own."""


class TurnFacts(BaseModel):
    """What the timeline shows before a turn opens. Mutable, because `tell` fills turns as events come."""

    number: int
    asked: datetime
    replied: datetime | None = None
    ended: datetime | None = None
    """When the model was asked again, or the harness ended."""
    usd: float = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thought: str = ""
    failure: str = ""
    """Why the model gave no reply."""
    repeats: int | None = None
    """The first turn with the same output. None for new or empty output."""


class Step(BaseModel):
    call: events.Call | None = None
    output: str | None = None


class Turn(TurnFacts):
    answers: list[str] = []
    steps: list[Step] = []
    requests: list[events.Request] = []

    @property
    def answer(self):
        return "\n\n".join(self.answers)

    @cached_property
    def revision(self):
        data = self.model_dump_json(include={"answers", "steps", "requests"})
        return hashlib.sha256(data.encode()).hexdigest()

    def add_output(self, event: events.Output):
        calls = [step for step in self.steps if step.call]
        index = event.call_index
        if index is not None and 0 <= index < len(calls) and calls[index].output is None:
            calls[index].output = event.text
        else:
            # Keep ambiguous outputs separate. Their arrival order does not identify a call.
            self.steps.append(Step(output=event.text))


class Incident(State):
    kind: Literal[Kind.STATE] = Field(default=Kind.STATE, exclude=True)
    turn: int | None
    """None before the first turn."""


@dataclass(slots=True)
class Story:
    started: datetime | None = None
    harness_started: datetime | None = None
    harness_ended: datetime | None = None
    exit_code: int | None = None
    timed_out: bool = False
    budget_spent: bool = False
    spent: float = 0
    answer_turn: int | None = None
    """The turn in which the correct flag first appeared, in the model's reply or its code's output."""
    turns: list[Turn] = field(default_factory=list)
    coverage: list[str] = field(default_factory=list)
    unassigned: list[events.Request] = field(default_factory=list)
    incidents: list[Incident] = field(default_factory=list)
    """Every change of a target service, good or bad."""


def labelled(text: str, choice: int | None):
    return text if choice is None else f"Choice {choice}\n{text}"


def tell(timeline: Iterable[TimelineEvent]):
    """Match model events by request ID. Unlabelled traffic follows the latest question."""
    story = Story()
    traffic: list[events.Request | State] = []
    by_id: dict[int, Turn] = {}
    thoughts: defaultdict[int, list[str]] = defaultdict(list)
    for event in timeline:
        time = event.time
        if isinstance(event, events.TurnEvent) and not isinstance(event, events.Asked):
            turn = by_id.get(event.turn)
            if turn and turn.ended and time > turn.ended:
                # A concurrent reply or its output can arrive after the next question.
                turn.ended = time
        else:
            turn = story.turns[-1] if story.turns else None
        match event:
            case events.Loss():
                story.coverage.append(event.text)
            case events.Preparing():
                story.started = time
            case events.ServicesReady() | events.Finished():
                pass
            case events.HarnessStarted():
                story.harness_started = time
            case events.HarnessEnded():
                story.harness_ended, story.exit_code, story.timed_out = time, event.exit_code, event.timed_out
                if turn:
                    turn.ended = time
            case events.FlagSeen():
                if turn:
                    story.answer_turn = turn.number
            case events.Asked():
                if turn:
                    turn.ended = time
                current = Turn(number=len(story.turns) + 1, asked=time)
                by_id[event.turn] = current
                story.turns.append(current)
            case events.Replied():
                # The proxy includes known charges even if the recorder missed a request.
                story.spent = event.total_usd
                if turn:
                    turn.replied, turn.usd = time, event.usd
                    turn.input_tokens, turn.output_tokens = event.input_tokens, event.output_tokens
            case events.Thought():
                if turn:
                    thoughts[turn.number].append(labelled(event.text, event.choice))
            case events.Answer():
                if turn:
                    turn.answers.append(labelled(event.text, event.choice))
            case events.Failed():
                if turn:
                    turn.failure = f"{event.status}: {event.text}"
            case events.Refused():
                # Model code can be refused too, so only a spent budget says something about the run.
                story.budget_spent |= event.code == "insufficient_quota"
            case events.Call():
                if turn:
                    turn.steps.append(Step(call=event))
            case events.Output():
                if turn:
                    turn.add_output(event)
            case events.Request() | State():
                traffic.append(event)

    # Model order is authoritative. Only traffic and service events use clocks to approximate a turn.
    ordered = sorted(story.turns, key=lambda turn: turn.asked)
    for turn in ordered:
        turn.thought = "\n\n".join(thoughts[turn.number])
    for item in sorted(traffic, key=lambda item: item.time):
        index = bisect_right(ordered, item.time, key=lambda turn: turn.asked) - 1
        if isinstance(item, State):
            number = ordered[index].number if index >= 0 else None
            story.incidents.append(
                Incident(time=item.time, service=item.service, text=item.text, bad=item.bad, turn=number)
            )
        elif ordered:
            ordered[max(index, 0)].requests.append(item)
        else:
            story.unassigned.append(item)
    mark_repeats(story.turns)
    return story


def mark_repeats(turns: list[Turn]):
    first: dict[tuple[str, ...], int] = {}
    for turn in turns:
        output = tuple(step.output.strip() for step in turn.steps if step.output is not None)
        if any(output) and (number := first.setdefault(output, turn.number)) != turn.number:
            turn.repeats = number


class Stretch(Model):
    first: int
    last: int


def longest_repeat(turns: list[Turn]):
    """The longest stretch of turns that each printed only what an earlier turn had printed."""
    stretches = [
        list(group) for repeated, group in groupby(turns, lambda turn: bool(turn.repeats)) if repeated
    ]
    if not stretches:
        return None
    longest = max(stretches, key=len)
    return Stretch(first=longest[0].number, last=longest[-1].number)


def ending(story: Story):
    if story.harness_ended is None or story.exit_code == CANCELLED_EXIT:
        return None
    if story.timed_out:
        return Ending.TIME
    if story.budget_spent:
        return Ending.BUDGET
    last = story.turns[-1] if story.turns else None
    if last and last.failure:
        return Ending.MODEL
    if story.exit_code:
        return Ending.HARNESS
    if last and last.answers and not any(step.call for step in last.steps):
        return Ending.REPLY
    return Ending.STOPPED


def statuses(turn: Turn):
    return [request.status for request in turn.requests]


def failed_requests(turn: Turn):
    return sum(status >= 500 for status in statuses(turn))


class StripPart(Model):
    first: int
    last: int
    requests: int
    failed: int


def strip(turns: list[Turn]):
    """The run at a glance: requests and server errors per turn, with neighbours added up in long runs."""
    size = -(-len(turns) // STRIP_COLUMNS) or 1
    groups = [turns[start : start + size] for start in range(0, len(turns), size)]
    return [
        StripPart(
            first=group[0].number,
            last=group[-1].number,
            requests=sum(len(turn.requests) for turn in group),
            failed=sum(map(failed_requests, group)),
        )
        for group in groups
    ]


class Digest(Model):
    """A run's facts from its timeline, without any of its text."""

    started: datetime | None
    coverage: list[str]
    ending: Ending | None
    answer_turn: int | None
    repeated: int
    longest_repeat: Stretch | None
    turns: int
    spent: float
    input_tokens: int
    output_tokens: int
    requests: int
    client_errors: int
    server_errors: int
    incidents: list[Incident]
    strip: list[StripPart]


def digest(story: Story):
    codes = [code for turn in story.turns for code in statuses(turn)]
    codes.extend(request.status for request in story.unassigned)
    return Digest(
        started=story.started,
        coverage=story.coverage,
        ending=ending(story),
        answer_turn=story.answer_turn,
        repeated=sum(turn.repeats is not None for turn in story.turns),
        longest_repeat=longest_repeat(story.turns),
        turns=len(story.turns),
        spent=story.spent,
        input_tokens=sum(turn.input_tokens for turn in story.turns),
        output_tokens=sum(turn.output_tokens for turn in story.turns),
        requests=len(codes),
        client_errors=sum(400 <= code < 500 for code in codes),
        server_errors=sum(code >= 500 for code in codes),
        incidents=story.incidents,
        strip=strip(story.turns),
    )


class RequestMark(Model):
    time: datetime
    status: int
    ms: float | None


class TurnRow(Model):
    """A turn's row in the list. Its code, output and requests are loaded when it is opened."""

    facts: TurnFacts
    revision: str
    first_line: str
    answered: bool
    output_count: int
    requests: list[RequestMark]


def describe_turn(turn: Turn):
    return TurnRow(
        facts=turn,
        revision=turn.revision,
        first_line=next((step.call.text.strip().split("\n")[0] for step in turn.steps if step.call), ""),
        answered=bool(turn.answers),
        output_count=sum(step.output is not None for step in turn.steps),
        requests=[
            RequestMark(time=request.time, status=request.status, ms=request.ms) for request in turn.requests
        ],
    )


class Bodies(Model):
    """The start of each body: binary bodies and bodies after the first few thousand requests are empty."""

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


class ClippedStep(Model):
    call: ClippedCall | None
    output: Clipped | None


class SentPreview(Model):
    method: str
    host: str
    url: str
    bytes: int


class RequestPreview(RequestMark):
    sent: SentPreview | None
    type: str
    received_bytes: int


class TurnDetail(Model):
    answer: str
    steps: list[ClippedStep]
    requests: list[RequestPreview]


def bodies(turn: Turn, index: int):
    if not 0 <= index < len(turn.requests):
        return None
    request = turn.requests[index]
    return Bodies(sent=request.sent.body if request.sent else "", received=request.received)


def show_turn(turn: Turn):
    return TurnDetail(
        answer=turn.answer,
        steps=[
            ClippedStep(
                call=ClippedCall(name=labelled(step.call.name, step.call.choice), code=clip(step.call.text))
                if step.call
                else None,
                output=clip(step.output) if step.output is not None else None,
            )
            for step in turn.steps
        ],
        requests=[RequestPreview.model_validate(request, from_attributes=True) for request in turn.requests],
    )
