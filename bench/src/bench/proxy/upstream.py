"""Forward one request and determine whether the provider charged for it."""

from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection, IncompleteRead
from io import BytesIO
from typing import final

from mcnulty.providers.base import Model, Provider, Tokens, cost
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from bench.proxy.config import Upstream
from bench.proxy.records import RequestBody, ResponseBody, error_body

UPSTREAM_SECONDS = 300
"""Longest silence from the provider, which sends a reply all at once."""
MAX_REPLY_BYTES = 16 * 1024 * 1024


@final
@dataclass(frozen=True, slots=True)
class Success:
    body: ResponseBody
    usage: Tokens
    charge: int
    status = 200
    retry = False


@dataclass(frozen=True, slots=True)
class Rejection:
    status: int
    body: ResponseBody
    retry: bool

    def __post_init__(self):
        if 200 <= self.status < 300:
            message = "a provider rejection cannot have a successful status"
            raise ValueError(message)


@final
@dataclass(frozen=True, slots=True)
class NotSent:
    body: ResponseBody
    status = 502
    retry = True


@final
@dataclass(frozen=True, slots=True)
class UnknownCharge:
    body: ResponseBody
    status = 502
    retry = False


@final
@dataclass(frozen=True, slots=True)
class Lost:
    """A sent request whose reply never arrived in full. The provider may have charged for it."""

    body: ResponseBody
    charge: int
    """The highest possible charge."""
    status = 502
    retry = True


type Reply = Success | Rejection | NotSent | Lost | UnknownCharge


def highest_charge(model: Model, request: RequestBody, earlier: int):
    """What a request can cost at most. A token is at least one byte, so the body's size bounds its tokens.
    `earlier` counts the tokens of the stored conversation it continues."""
    limits = (request.max_output_tokens, request.max_completion_tokens, request.max_tokens)
    given = max((limit for limit in limits if limit is not None), default=model.max_output_tokens)
    outputs = min(given, model.max_output_tokens)
    inputs = len(request.encoded()) + earlier
    written = inputs if model.pricing.written > model.pricing.fresh else 0
    return cost(model.pricing, Tokens(inputs=inputs, cached=0, written=written, outputs=outputs))


class ProviderError(BaseModel, frozen=True, strict=True):
    code: str | None = None
    type: str | None = None


def rejection(status: int, data: bytes):
    """Only these signals from upstream errors are useful to the SDK or controller."""
    try:
        detail = ProviderError.model_validate(ResponseBody.model_validate_json(data).error)
    except ValidationError:
        detail = ProviderError()
    code = detail.code
    if code not in {"context_length_exceeded", "invalid_api_key", "rate_limit_exceeded"}:
        code = "bench_proxy"
    # The harness must see an empty account as an error, because this code means that the run's own budget is
    # spent. OpenAI gives it as the type of several codes.
    empty = "insufficient_quota" in (detail.code, detail.type)
    message = f"provider returned HTTP {status}" + (", because the account is out of credit" if empty else "")
    error: dict[str, JsonValue] = {"message": message, "type": code, "code": code}
    retry = not empty and (status in (408, 409, 429) or status >= 500)
    return Rejection(status, ResponseBody(error=error), retry=retry)


JSON = TypeAdapter(JsonValue)


def redact(value: JsonValue, secrets: tuple[str, ...]) -> JsonValue:
    def clean(text: str):
        for secret in secrets:
            text = text.replace(secret, "[redacted]")
        return text

    match value:
        case str():
            return clean(value)
        case list():
            return [redact(item, secrets) for item in value]
        case dict():
            return {clean(key): redact(item, secrets) for key, item in value.items()}
        case _:
            return value


def price_reply(data: bytes, provider: Provider, model: Model, secrets: tuple[str, ...]):
    try:
        # Redact decoded strings, including escaped characters and JSON keys. Send the exact logged body.
        reply = ResponseBody.model_validate(redact(JSON.validate_json(data), secrets))
        usage = provider.count_tokens(reply.usage)
    except ValueError, RecursionError:
        message = f"the {provider.api} reply has no usage the proxy can count"
        return UnknownCharge(error_body(message))
    return Success(reply, usage, cost(model.pricing, usage))


def read_body(response: HTTPResponse):
    # Without Content-Length, a single large read can allocate the entire reply limit.
    buffer = BytesIO()
    while chunk := response.read(min(65536, MAX_REPLY_BYTES + 1 - buffer.tell())):
        _ = buffer.write(chunk)
        if buffer.tell() > MAX_REPLY_BYTES:
            return UnknownCharge(error_body("oversized upstream reply"))
    data = buffer.getvalue()
    # With a read limit, http.client silently returns a truncated body on disconnect.
    length = response.getheader("Content-Length")
    if length is not None and not response.getheader("Transfer-Encoding") and len(data) != int(length):
        raise IncompleteRead(data)
    return data


def exchange(
    provider: Provider,
    upstream: Upstream,
    model: Model,
    request: RequestBody,
    secrets: tuple[str, ...],
    highest: int | None,
) -> Reply:
    """Only a failure before sending or an explicit rejection is known to cost zero. `highest` is the most
    the request can cost, or None when that is unknown."""
    base = upstream.base
    connection_type = HTTPSConnection if base.scheme == "https" else HTTPConnection
    headers = {"Authorization": f"Bearer {upstream.key}", "Content-Type": "application/json"}
    sent = False
    try:
        with closing(connection_type(base.netloc, timeout=UPSTREAM_SECONDS)) as connection:
            connection.connect()
            # Even a failed write may have sent the request.
            sent = True
            connection.request("POST", base.path + provider.path, request.encoded(), headers)
            with connection.getresponse() as response:
                data = read_body(response)
                if isinstance(data, UnknownCharge):
                    return data
                if not 200 <= response.status < 300:
                    return rejection(response.status, data)
    except (OSError, HTTPException, ValueError) as error:
        failure = error_body(f"upstream failed: {type(error).__name__}")
        if not sent:
            return NotSent(failure)
        return UnknownCharge(failure) if highest is None else Lost(failure, highest)
    return price_reply(data, provider, model, secrets)
