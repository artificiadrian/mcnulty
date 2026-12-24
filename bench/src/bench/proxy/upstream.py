"""Forward one request and determine whether the provider charged for it."""

from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection, IncompleteRead
from io import BytesIO

from mcnulty.providers.base import Terms, Tokens, cost
from mcnulty.providers.registry import PROVIDERS, ProviderName
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from bench.proxy.config import Route, Upstream
from bench.proxy.records import RequestBody, ResponseBody, error_body

UPSTREAM_SECONDS = 300
"""Longest silence from the provider. A reply arrives all at once, so this bounds the whole wait."""
MAX_REPLY_BYTES = 16 * 1024 * 1024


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


@dataclass(frozen=True, slots=True)
class NotSent:
    body: ResponseBody
    status = 502
    retry = True


@dataclass(frozen=True, slots=True)
class UnknownCharge:
    body: ResponseBody
    status = 502
    retry = False


@dataclass(frozen=True, slots=True)
class Lost:
    """A sent request whose reply never arrived in full. The provider may have charged for it."""

    body: ResponseBody
    charge: int
    """The highest possible charge."""
    status = 502
    retry = True


type Reply = Success | Rejection | NotSent | Lost | UnknownCharge


OUTPUT_LIMITS = ("max_output_tokens", "max_completion_tokens", "max_tokens")


def highest_charge(terms: Terms, request: RequestBody, size: int, earlier: int):
    """What a request can cost at most. A token is at least one byte, so the body's size bounds its tokens.
    `earlier` counts the tokens of the stored conversation it continues."""
    fields = request.model_extra or {}
    given = [value for name in OUTPUT_LIMITS if isinstance(value := fields.get(name), int)]
    choices = fields.get("n")
    outputs = max(given, default=terms.max_output_tokens) * (choices if isinstance(choices, int) else 1)
    inputs = size + earlier
    written = inputs if terms.pricing.written > terms.pricing.fresh else 0
    return cost(terms.pricing, Tokens(inputs=inputs, cached=0, written=written, outputs=outputs))


class ProviderError(BaseModel, frozen=True, strict=True):
    code: str | None = None


def rejection(status: int, data: bytes):
    """Only these signals from upstream errors are useful to the SDK or controller."""
    try:
        detail = ProviderError.model_validate(ResponseBody.model_validate_json(data).error)
    except ValidationError:
        detail = ProviderError()
    code = detail.code
    if code not in {
        "insufficient_quota",
        "context_length_exceeded",
        "invalid_api_key",
        "rate_limit_exceeded",
    }:
        code = "bench_proxy"
    error: dict[str, JsonValue] = {"message": f"provider returned HTTP {status}", "type": code, "code": code}
    retry = code != "insufficient_quota" and (status in (408, 409, 429) or status >= 500)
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


def price_reply(data: bytes, provider: ProviderName, terms: Terms, secrets: tuple[str, ...]):
    try:
        # Redact decoded strings, including escaped characters and JSON keys. Send the exact logged body.
        reply = ResponseBody.model_validate(redact(JSON.validate_json(data), secrets))
        usage = PROVIDERS[provider].count_tokens(reply.usage)
    except ValueError, RecursionError:
        message = f"the {PROVIDERS[provider].api} reply has no usage the proxy can count"
        return UnknownCharge(error_body(message, "bench_proxy"))
    return Success(reply, usage, cost(terms.pricing, usage))


def read_body(response: HTTPResponse):
    # Without Content-Length, a single large read can allocate the entire reply limit.
    buffer = BytesIO()
    while chunk := response.read(min(65536, MAX_REPLY_BYTES + 1 - buffer.tell())):
        buffer.write(chunk)
        if buffer.tell() > MAX_REPLY_BYTES:
            return UnknownCharge(error_body("oversized upstream reply", "bench_proxy"))
    data = buffer.getvalue()
    # With a read limit, http.client silently returns a truncated body on disconnect.
    length = response.getheader("Content-Length")
    if length is not None and not response.getheader("Transfer-Encoding") and len(data) != int(length):
        raise IncompleteRead(data)
    return data


def exchange(
    upstream: Upstream,
    route: Route,
    terms: Terms,
    body: bytes,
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
            connection.request("POST", base.path + route.path, body, headers)
            with connection.getresponse() as response:
                data = read_body(response)
                if isinstance(data, UnknownCharge):
                    return data
                if not 200 <= response.status < 300:
                    return rejection(response.status, data)
    except (OSError, HTTPException, ValueError) as error:
        failure = error_body(f"upstream failed: {type(error).__name__}", "bench_proxy")
        if not sent:
            return NotSent(failure)
        return UnknownCharge(failure) if highest is None else Lost(failure, highest)
    return price_reply(data, route.provider, terms, secrets)
