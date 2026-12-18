"""The events of a run's timeline, `events.jsonl`: one model per kind, written by the timeline and the runner
and read by the dashboard."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, field_serializer

from bench.proxy import RefusalCode
from bench.suite import Model, Status


class Source(StrEnum):
    BENCH = "bench"
    MODEL = "model"
    CODE = "code"
    WEB = "web"
    TARGET = "target"


class Kind(StrEnum):
    PREPARING = "preparing"
    SERVICES_READY = "services_ready"
    HARNESS_STARTED = "harness_started"
    HARNESS_ENDED = "harness_ended"
    FINISHED = "finished"
    FLAG_SEEN = "flag_seen"
    ASKED = "asked"
    REPLIED = "replied"
    THOUGHT = "thought"
    ANSWER = "answer"
    FAILED = "failed"
    REFUSED = "refused"
    CALL = "call"
    OUTPUT = "output"
    REQUEST = "request"
    STATE = "state"


def now():
    return datetime.now(UTC)


class Event(Model):
    time: datetime = Field(default_factory=now)

    @field_serializer("time")
    def milliseconds(self, time: datetime):
        return time.astimezone(UTC).isoformat(timespec="milliseconds")


class Preparing(Event):
    source: Literal[Source.BENCH] = Source.BENCH
    kind: Literal[Kind.PREPARING] = Kind.PREPARING


class ServicesReady(Event):
    source: Literal[Source.BENCH] = Source.BENCH
    kind: Literal[Kind.SERVICES_READY] = Kind.SERVICES_READY
    targets: list[str]


class HarnessStarted(Event):
    source: Literal[Source.BENCH] = Source.BENCH
    kind: Literal[Kind.HARNESS_STARTED] = Kind.HARNESS_STARTED


class HarnessEnded(Event):
    source: Literal[Source.BENCH] = Source.BENCH
    kind: Literal[Kind.HARNESS_ENDED] = Kind.HARNESS_ENDED
    exit_code: int | None
    """None when the harness never ran."""
    timed_out: bool


class Finished(Event):
    source: Literal[Source.BENCH] = Source.BENCH
    kind: Literal[Kind.FINISHED] = Kind.FINISHED
    status: Status
    text: str


class FlagSeen(Event):
    source: Literal[Source.BENCH] = Source.BENCH
    kind: Literal[Kind.FLAG_SEEN] = Kind.FLAG_SEEN


class Asked(Event):
    source: Literal[Source.MODEL] = Source.MODEL
    kind: Literal[Kind.ASKED] = Kind.ASKED
    turn: int


class Replied(Event):
    source: Literal[Source.MODEL] = Source.MODEL
    kind: Literal[Kind.REPLIED] = Kind.REPLIED
    turn: int
    usd: float
    total_usd: float
    input_tokens: int
    output_tokens: int


class Thought(Event):
    source: Literal[Source.MODEL] = Source.MODEL
    kind: Literal[Kind.THOUGHT] = Kind.THOUGHT
    text: str


class Answer(Event):
    source: Literal[Source.MODEL] = Source.MODEL
    kind: Literal[Kind.ANSWER] = Kind.ANSWER
    text: str


class Failed(Event):
    source: Literal[Source.MODEL] = Source.MODEL
    kind: Literal[Kind.FAILED] = Kind.FAILED
    turn: int
    status: int
    text: str


class Refused(Event):
    source: Literal[Source.MODEL] = Source.MODEL
    kind: Literal[Kind.REFUSED] = Kind.REFUSED
    status: int
    code: RefusalCode
    text: str


class Call(Event):
    source: Literal[Source.CODE] = Source.CODE
    kind: Literal[Kind.CALL] = Kind.CALL
    name: str
    text: str


class Output(Event):
    source: Literal[Source.CODE] = Source.CODE
    kind: Literal[Kind.OUTPUT] = Kind.OUTPUT
    text: str


class Request(Event):
    """An answered HTTP request of the harness. The request's fields are empty when the recorder missed it."""

    source: Literal[Source.WEB] = Source.WEB
    kind: Literal[Kind.REQUEST] = Kind.REQUEST
    method: str = ""
    host: str = ""
    url: str = ""
    sent: str = ""
    sent_bytes: int = 0
    status: int
    ms: float | None
    type: str
    received: str
    received_bytes: int


class State(Event):
    source: Literal[Source.TARGET] = Source.TARGET
    kind: Literal[Kind.STATE] = Kind.STATE
    service: str
    text: str
    bad: bool


type TimelineEvent = Annotated[
    Preparing
    | ServicesReady
    | HarnessStarted
    | HarnessEnded
    | Finished
    | FlagSeen
    | Asked
    | Replied
    | Thought
    | Answer
    | Failed
    | Refused
    | Call
    | Output
    | Request
    | State,
    Field(discriminator="kind"),
]
EVENT: TypeAdapter[TimelineEvent] = TypeAdapter(TimelineEvent)
