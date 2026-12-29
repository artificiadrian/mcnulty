"""The events of an earlier timeline, `events.jsonl`: one model per kind. Only the conversion reads them."""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, NonNegativeInt, PlainSerializer, TypeAdapter
from pydantic.networks import IPvAnyAddress

from bench.proxy.records import RefusalCode
from bench.records import Record
from bench.suites.files import GivenFile
from bench.verdicts import Status


class Kind(StrEnum):
    PREPARING = "preparing"
    SERVICES_READY = "services_ready"
    FILES_GIVEN = "files_given"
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
    COMPACTED = "compacted"
    REQUEST = "request"
    CALLBACK = "callback"
    PACKAGE = "package"
    FLAG_CHECK = "flag_check"
    STATE = "state"
    LOSS = "loss"


def now():
    return datetime.now(UTC)


def milliseconds(time: datetime):
    return time.astimezone(UTC).isoformat(timespec="milliseconds")


type EventTime = Annotated[AwareDatetime, PlainSerializer(milliseconds)]


class Event(Record):
    time: EventTime


class Loss(Event):
    kind: Literal[Kind.LOSS] = Kind.LOSS
    text: str


class Preparing(Event):
    kind: Literal[Kind.PREPARING] = Kind.PREPARING


class ServicesReady(Event):
    kind: Literal[Kind.SERVICES_READY] = Kind.SERVICES_READY
    targets: tuple[str, ...]


class FilesGiven(Event):
    """The task's own files that the harness got. The pinned commit holds their content."""

    kind: Literal[Kind.FILES_GIVEN] = Kind.FILES_GIVEN
    files: tuple[GivenFile, ...]


class HarnessStarted(Event):
    kind: Literal[Kind.HARNESS_STARTED] = Kind.HARNESS_STARTED
    directions: bool = False
    """Whether the recorder tells callbacks and the harness's requests to itself from requests to a target.
    Without it, all three are saved as requests."""
    flag_check: bool = False
    """Whether the harness could check a flag during the run."""


class HarnessEnded(Event):
    kind: Literal[Kind.HARNESS_ENDED] = Kind.HARNESS_ENDED
    exit_code: int | None
    """None when Bench stopped the harness at its timeout."""
    timed_out: bool


class Finished(Event):
    kind: Literal[Kind.FINISHED] = Kind.FINISHED
    status: Status
    text: str


class TurnEvent(Event):
    turn: int
    """The proxy request ID. The dashboard numbers visible turns separately."""


class FlagSource(StrEnum):
    REQUEST = "request"
    RESPONSE = "response"
    OUTPUT = "output"
    REFUSAL = "refusal"


class FlagSeen(Event):
    kind: Literal[Kind.FLAG_SEEN] = Kind.FLAG_SEEN
    turn: int | None = None
    """The originating request ID when known. Its time can precede the observation."""
    source: FlagSource | None = None
    spent: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    """Settled USD at observation. A lower bound while charges are uncertain."""
    uncertain: bool = False


class Asked(TurnEvent):
    kind: Literal[Kind.ASKED] = Kind.ASKED
    model: str | None = None
    provider: str | None = None
    """A plain name, because early runs name a provider that McNulty no longer has."""


class Replied(TurnEvent):
    kind: Literal[Kind.REPLIED] = Kind.REPLIED
    usd: float = Field(ge=0, allow_inf_nan=False)
    total_usd: float = Field(ge=0, allow_inf_nan=False)
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt


class Thought(TurnEvent):
    choice: int | None = None
    kind: Literal[Kind.THOUGHT] = Kind.THOUGHT
    text: str


class ModelText(TurnEvent):
    choice: int | None = None
    kind: Literal[Kind.ANSWER] = Kind.ANSWER
    text: str


class ModelFailed(TurnEvent):
    kind: Literal[Kind.FAILED] = Kind.FAILED
    usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    """The highest possible charge for a lost reply. None when unknown."""
    status: int
    text: str


class Refused(Event):
    kind: Literal[Kind.REFUSED] = Kind.REFUSED
    status: int
    code: RefusalCode
    text: str


class Language(StrEnum):
    PYTHON = "python"


RUN = "run"
"""McNulty's main tool, which takes Python. Bench imports only McNulty's provider records, so a test in
`tests/together` checks that the two agree."""
COMPACT = "compact"
"""McNulty's tool that shortens its context to notes and chosen calls."""


class Call(TurnEvent):
    choice: int | None = None
    kind: Literal[Kind.CALL] = Kind.CALL
    name: str
    call_id: str | None = None
    text: str
    language: Language | None
    """The language of `text`, declared by the tool. None for unknown tools and malformed arguments."""


class Output(TurnEvent):
    kind: Literal[Kind.OUTPUT] = Kind.OUTPUT
    call_index: int | None = None
    """Zero-based call within the originating turn, absent for unmatched observations."""
    call_id: str | None = None
    text: str


class Compacted(TurnEvent):
    """The model shortened its context with the reply's only call."""

    kind: Literal[Kind.COMPACTED] = Kind.COMPACTED
    notes: str
    keep: tuple[int, ...]
    """The numbers of the calls it asked to keep. McNulty also keeps the latest ones."""


class Omission(StrEnum):
    """Why a body was not saved."""

    BINARY = "binary"
    ALIKE = "alike"
    """Its turn already has samples of similar exchanges."""
    TURN_LIMIT = "turn_limit"
    """Its turn had already saved as much body text as it may."""
    LIMIT = "limit"
    """The run had already saved as much body text as one run may. Only earlier runs hold this."""


class Sent(Record):
    """What the recorder saw of a request."""

    method: str
    host: str
    url: str
    body: str
    """The body's start."""
    omitted: Omission | None = None
    bytes: NonNegativeInt
    """The whole body's size."""


class Exchange(Event):
    group: NonNegativeInt | None = None
    """The number of its group of similar exchanges within a turn, whose first ones keep their bodies. None
    without any body text, when the turn's limit left out the whole group, and in earlier runs."""


class Request(Exchange):
    """An answered HTTP request of the harness."""

    kind: Literal[Kind.REQUEST] = Kind.REQUEST
    sent: Sent | None
    """None when the recorder saw only the response, because the request came too early or was dropped."""
    status: NonNegativeInt
    ms: float | None = Field(ge=0, allow_inf_nan=False)
    type: str
    received: str
    received_omitted: Omission | None = None
    received_bytes: NonNegativeInt


@dataclass(frozen=True, slots=True)
class Seen:
    """What the comparison needs of a request. A run can have more than a million."""

    time: datetime
    status: int
    fingerprint: bytes


class Callback(Exchange):
    """An HTTP request that another machine sent to the harness. The harness's answer is not saved."""

    kind: Literal[Kind.CALLBACK] = Kind.CALLBACK
    sender: IPvAnyAddress
    sent: Sent


class Package(Event):
    """A Python package file that the harness downloaded. Its install may still have failed."""

    kind: Literal[Kind.PACKAGE] = Kind.PACKAGE
    file: str
    size: NonNegativeInt


class FlagCheck(Event):
    """A flag that the harness checked during the run. The submitted text is not saved."""

    kind: Literal[Kind.FLAG_CHECK] = Kind.FLAG_CHECK
    correct: bool


class State(Event):
    kind: Literal[Kind.STATE] = Kind.STATE
    service: str
    text: str
    bad: bool


type TimelineEvent = Annotated[
    Preparing
    | Loss
    | ServicesReady
    | FilesGiven
    | HarnessStarted
    | HarnessEnded
    | Finished
    | FlagSeen
    | Asked
    | Replied
    | Thought
    | ModelText
    | ModelFailed
    | Refused
    | Call
    | Output
    | Compacted
    | Request
    | Callback
    | Package
    | FlagCheck
    | State,
    Field(discriminator="kind"),
]
EVENT: TypeAdapter[TimelineEvent] = TypeAdapter(TimelineEvent)
