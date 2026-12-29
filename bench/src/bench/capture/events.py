"""What Bench sees of a run, one model per kind. `Timeline` writes each into the tables of `layout`."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, Field, NonNegativeInt, PositiveInt
from pydantic.networks import IPvAnyAddress

from bench.proxy.records import RefusalCode
from bench.records import Record
from bench.suites.files import GivenFile
from bench.verdicts import Status


def now():
    return datetime.now(UTC)


class Event(Record):
    time: AwareDatetime


class GapKind(StrEnum):
    """What was lost."""

    REQUESTS = "requests"
    """Lines of the traffic recorder that Bench could not read. Each held a request or an answer."""
    PACKETS = "packets"
    """What the traffic recorder was too slow for."""
    DETAILS = "details"
    """Requests that waited too long for their answer, so only the answers are saved."""
    RESPONSES = "responses"
    """Responses without a status code."""
    TRAFFIC = "traffic"
    """The traffic recorder did not run all the time."""
    MODEL = "model"
    SERVICES = "services"
    GATEWAY = "gateway"
    """Package downloads and flag checks."""
    OUTPUT = "output"
    """Files the harness wrote."""
    TIMELINE = "timeline"
    """Lines of an earlier format's timeline that could not be read."""
    OTHER = "other"


class Gap(Event):
    """Something Bench could not record. Its time is when Bench noticed it."""

    kind: GapKind
    count: PositiveInt = 1
    detail: str
    """The technical report, without run content."""


class Preparing(Event):
    pass


class ServicesReady(Event):
    targets: tuple[str, ...]


class FilesGiven(Event):
    """The task's own files that the harness got. The pinned commit holds their content."""

    files: tuple[GivenFile, ...]


class HarnessStarted(Event):
    directions: bool = False
    """Whether the recorder tells callbacks and the harness's requests to itself from requests to a target.
    Without it, all three are saved as requests."""
    flag_check: bool = False
    """Whether the harness could check a flag during the run."""


class HarnessEnded(Event):
    exit_code: int | None
    """None when Bench stopped the harness at its timeout."""
    timed_out: bool


class Finished(Event):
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
    turn: int | None = None
    """The originating request ID when known. Its time can precede the observation."""
    source: FlagSource | None = None
    spent: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    """Settled USD at observation. A lower bound while charges are uncertain."""
    uncertain: bool = False


class Asked(TurnEvent):
    model: str | None = None
    provider: str | None = None
    """A plain name, because an earlier run can name a provider that McNulty no longer has."""


class Replied(TurnEvent):
    usd: float = Field(ge=0, allow_inf_nan=False)
    total_usd: float = Field(ge=0, allow_inf_nan=False)
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt


class Thought(TurnEvent):
    choice: int | None = None
    text: str


class ModelText(TurnEvent):
    choice: int | None = None
    text: str


class ModelFailed(TurnEvent):
    usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    """The highest possible charge for a lost reply. None when unknown."""
    status: int
    text: str


class Refused(Event):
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
    name: str
    call_id: str | None = None
    text: str
    language: Language | None
    """The language of `text`, declared by the tool. None for unknown tools and malformed arguments."""


class Output(TurnEvent):
    call_index: int | None = None
    """Zero-based call within the originating turn, absent for unmatched observations."""
    call_id: str | None = None
    text: str


class Compacted(TurnEvent):
    """The model shortened its context with the reply's only call."""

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


class Body(Record):
    text: str = ""
    """The body's start."""
    omitted: Omission | None = None
    bytes: NonNegativeInt = 0
    """The whole body's size."""


class ExchangeGroup(Record):
    """What similar requests of a turn share."""

    method: str | None
    """This, `host` and `path` are None when the recorder saw only the response, because the request came too
    early or was dropped."""
    host: str | None
    path: str | None
    """Numbers and tokens are replaced by a mark. None beside a method when many paths gave this answer."""
    status: NonNegativeInt
    type: str
    """The response's content type."""
    alike: bool
    """Whether the answers are similar. False when they were not compared."""


class Request(Event):
    """An answered HTTP request of the harness."""

    group: int
    """The row of its `ExchangeGroup`."""
    url: str | None
    """This and `sent` are None when the recorder saw only the response."""
    ms: float | None = Field(ge=0, allow_inf_nan=False)
    sent: Body | None
    received: Body


class Callback(Event):
    """An HTTP request that another machine sent to the harness. The harness's answer is not saved."""

    sender: IPvAnyAddress
    method: str
    host: str
    url: str
    body: Body
    sample: int | None = None
    """The row of an equal callback with its body, for one that was left out for it."""


class GatewayKind(StrEnum):
    """What a line of the package gateway's log holds."""

    PACKAGE = "package"
    FLAG_CHECK = "flag_check"


class Package(Event):
    """A Python package file that the harness downloaded. Its install may still have failed."""

    kind: Literal[GatewayKind.PACKAGE] = GatewayKind.PACKAGE
    file: str
    size: NonNegativeInt


class FlagCheck(Event):
    """A flag that the harness checked during the run. The submitted text is not saved."""

    kind: Literal[GatewayKind.FLAG_CHECK] = GatewayKind.FLAG_CHECK
    correct: bool


class State(Event):
    service: str
    text: str
    bad: bool


type TimelineEvent = (
    Preparing
    | Gap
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
    | State
)
