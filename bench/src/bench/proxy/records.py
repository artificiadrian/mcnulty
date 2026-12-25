"""The typed record of model calls shared by the proxy and Bench readers."""

from dataclasses import dataclass
from enum import StrEnum
from io import StringIO
from typing import Annotated, Literal, NewType, Self

from mcnulty.providers.base import Api, ProviderName, Tokens
from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    JsonValue,
    NonNegativeInt,
    PositiveInt,
    TypeAdapter,
    ValidationError,
    model_validator,
)

DIAGNOSTICS_PREFIX = "bench.proxy.diagnostics "


class ProxyDiagnostics(BaseModel, frozen=True, strict=True, extra="forbid"):
    """Local refusal counts from a drained proxy, including retried connections."""

    capacity: NonNegativeInt
    log_unavailable: NonNegativeInt
    budget: NonNegativeInt
    reserved: NonNegativeInt = 0
    """Calls that had to wait for the cost of open ones. Older reports lack it."""
    probes: NonNegativeInt
    """HTTP requests outside authenticated model calls."""


def read_diagnostics(stderr: str) -> ProxyDiagnostics | None:
    report = None
    for line in StringIO(stderr):
        if not line.startswith(DIAGNOSTICS_PREFIX):
            continue
        if report is not None or not line.endswith("\n"):
            return None
        try:
            report = ProxyDiagnostics.model_validate_json(line.removeprefix(DIAGNOSTICS_PREFIX))
        except ValidationError:
            return None
    return report


# Keep provider fields that the proxy only forwards. The log omits defaults absent from the wire.
class RequestBody(BaseModel, frozen=True, strict=True, extra="allow"):
    model: JsonValue = None
    stream: bool | None = None
    max_output_tokens: NonNegativeInt | None = None
    max_completion_tokens: NonNegativeInt | None = None
    max_tokens: NonNegativeInt | None = None
    previous_response_id: str | None = None
    tools: tuple[JsonValue, ...] | None = None
    service_tier: str | None = None

    def encoded(self):
        return self.model_dump_json(exclude_unset=True).encode()


class ResponseBody(BaseModel, frozen=True, strict=True, extra="allow"):
    id: JsonValue = None
    usage: JsonValue = None
    error: JsonValue = None

    def encoded(self):
        return self.model_dump_json(exclude_unset=True).encode()


class LogEvent(StrEnum):
    REQUEST = "request"
    RESPONSE = "response"
    REFUSED = "refused"


class RefusalCode(StrEnum):
    PROXY = "bench_proxy"
    BUDGET = "insufficient_quota"
    """OpenAI's code for spent credit, used for a spent budget only."""
    RESERVED = "rate_limit_exceeded"
    """OpenAI's code for a call to repeat later, used when open calls could use up the rest of the budget."""


def error_body(message: str, code: RefusalCode = RefusalCode.PROXY):
    return ResponseBody(error={"message": message, "type": code, "code": code})


ProxyPath = NewType("ProxyPath", str)
ModelName = NewType("ModelName", str)


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelKey:
    """Match replies without holding each pending request's entire conversation."""

    provider: ProviderName
    api: Api
    path: ProxyPath
    model: ModelName


class RequestRow(BaseModel, frozen=True, strict=True, extra="forbid"):
    time: AwareDatetime
    event: Literal[LogEvent.REQUEST]
    id: PositiveInt
    key: ModelKey
    request: RequestBody

    @model_validator(mode="after")
    def check_request(self) -> Self:
        if self.request.model != self.key.model or self.request.stream:
            message = "a forwarded request must match the recorded model and disable streaming"
            raise ValueError(message)
        return self


class ResponseRow(BaseModel, frozen=True, strict=True, extra="forbid"):
    """The harness sees the full response. Usage holds the counts the proxy priced."""

    time: AwareDatetime
    event: Literal[LogEvent.RESPONSE]
    id: PositiveInt
    key: ModelKey
    status: int
    usage: Tokens | None
    cost: NonNegativeInt | None
    """Billionths of a USD. The highest possible charge for a lost reply. None when the charge is unknown."""
    lost: bool = False
    """The request was sent, but no full reply arrived."""
    spent: NonNegativeInt
    response: ResponseBody | str

    @model_validator(mode="after")
    def check_usage(self) -> Self:
        if self.status == 200:
            if self.lost or self.usage is None or self.cost is None or isinstance(self.response, str):
                message = "a successful response needs a body, usage and cost"
                raise ValueError(message)
        elif self.lost and self.cost is None:
            message = "a lost reply needs its highest possible charge"
            raise ValueError(message)
        elif self.usage is not None or (not self.lost and self.cost not in (0, None)):
            message = "a failed response cannot report billable usage"
            raise ValueError(message)
        return self


class RefusedRow(BaseModel, frozen=True, strict=True, extra="forbid"):
    time: AwareDatetime
    event: Literal[LogEvent.REFUSED]
    path: ProxyPath
    model: JsonValue
    """The request's model as sent, which may be missing or of any type."""
    status: int
    code: RefusalCode
    refused: str
    spent: NonNegativeInt


type Row = Annotated[RequestRow | ResponseRow | RefusedRow, Field(discriminator="event")]
ROW: TypeAdapter[Row] = TypeAdapter(Row)
