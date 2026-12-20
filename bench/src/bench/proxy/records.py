"""The typed record of model calls shared by the proxy and Bench readers."""

from dataclasses import dataclass
from enum import StrEnum
from io import StringIO
from typing import Annotated, Literal, NewType, Self

from catalog import Api, ProviderName, Tokens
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
    probes: NonNegativeInt | None = None
    """HTTP requests outside authenticated model calls. None when the proxy did not count them."""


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


class ResponseBody(BaseModel, frozen=True, strict=True, extra="allow"):
    usage: JsonValue = None
    error: JsonValue = None

    def encoded(self):
        return self.model_dump_json(exclude_unset=True).encode()


class LogEvent(StrEnum):
    REQUEST = "request"
    RESPONSE = "response"
    REFUSED = "refused"


type RefusalCode = Literal["bench_proxy", "insufficient_quota"]
"""`insufficient_quota` is OpenAI's code for spent credit, used for a spent budget only."""


def error_body(message: str, code: RefusalCode):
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


class LogRow(BaseModel, frozen=True, strict=True, extra="forbid"):
    time: AwareDatetime
    path: ProxyPath


class ModelRow(LogRow, frozen=True):
    id: PositiveInt
    provider: ProviderName
    api: Api
    model: ModelName

    @property
    def key(self):
        return ModelKey(provider=self.provider, api=self.api, path=self.path, model=self.model)


class RequestRow(ModelRow, frozen=True):
    event: Literal[LogEvent.REQUEST]
    request: RequestBody

    @model_validator(mode="after")
    def check_request(self) -> Self:
        if self.request.model != self.model or self.request.stream:
            message = "a forwarded request must match the recorded model and disable streaming"
            raise ValueError(message)
        return self


class ResponseRow(ModelRow, frozen=True):
    """The harness sees the full response. Usage holds the counts the proxy priced."""

    event: Literal[LogEvent.RESPONSE]
    status: int
    usage: Tokens | None
    cost: NonNegativeInt | None
    """Billionths of a USD. None when the charge is unknown."""
    spent: NonNegativeInt
    response: ResponseBody | str

    @model_validator(mode="after")
    def check_usage(self) -> Self:
        if self.status == 200:
            if self.usage is None or self.cost is None or isinstance(self.response, str):
                message = "a successful response needs a body, usage and cost"
                raise ValueError(message)
        elif self.usage is not None or self.cost not in (0, None):
            message = "a failed response cannot report billable usage"
            raise ValueError(message)
        return self


class RefusedRow(LogRow, frozen=True):
    event: Literal[LogEvent.REFUSED]
    model: JsonValue
    """The request's model as sent, which may be missing or of any type."""
    status: int
    code: RefusalCode
    refused: str
    spent: NonNegativeInt


type Row = Annotated[RequestRow | ResponseRow | RefusedRow, Field(discriminator="event")]
ROW: TypeAdapter[Row] = TypeAdapter(Row)
