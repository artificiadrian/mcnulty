"""Model proxy: forwards a harness's model calls to the provider with the real key and enforces the run's
budget.

Routes by path prefix. The harness gets `<PROVIDER>_BASE_URL=http://<proxy>/<provider><base path>`, such as
`http://model-proxy:8000/groq/openai/v1`, and the proxy forwards `<path>` under it to the provider's API base
URL. Model names pass through unchanged.

Runs alone in a container built from `proxy.Dockerfile`, with `catalog` for providers, prices and usage
counting. The harness holds a per-run token, never the key. Each request is
logged to stdout as JSON when it arrives and when it is answered, with both bodies.
"""

import hmac
import os
import signal
import socket
import sys
from collections.abc import Mapping
from contextlib import closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from http.client import HTTPConnection, HTTPException, HTTPSConnection, IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Condition, Lock
from time import monotonic
from typing import Annotated, Literal, Self, override
from urllib.parse import SplitResult, urlsplit

from catalog import PROVIDERS, Api, Pricing, ProviderName, Tokens, cost, count_tokens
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

PORT = 8000
DRAIN_SECONDS = 5
UPSTREAM_SECONDS = 600
MAX_CLIENTS = 32
CLIENT_SECONDS = 30
MAX_REPLY_BYTES = 16 * 1024 * 1024
MAX_BODY_BYTES = 64 * 1024 * 1024


# Keep provider fields that the proxy only forwards. The log omits defaults absent from the wire.
class RequestBody(BaseModel, frozen=True, strict=True, extra="allow"):
    model: JsonValue = None
    stream: bool | None = None


class ResponseBody(BaseModel, frozen=True, strict=True, extra="allow"):
    usage: JsonValue = None
    error: JsonValue = None

    def encoded(self):
        return self.model_dump_json(exclude_unset=True).encode()


def proxy_path(name: ProviderName):
    """Path of the provider's API base URL on the proxy: the provider's name plus its real base path."""
    return f"/{name}{urlsplit(PROVIDERS[name].base_url).path}"


@dataclass(frozen=True, slots=True)
class Route:
    provider: ProviderName
    path: str
    """Path under the provider's API base URL."""
    api: Api


ROUTES = {
    proxy_path(name) + path: Route(name, path, api)
    for name, provider in PROVIDERS.items()
    for path, api in provider.paths.items()
}


def harness_variables(base_url: str, token: str):
    """Environment that points each provider's SDK at the proxy at `base_url`."""
    variables: dict[str, str] = {}
    for name, provider in PROVIDERS.items():
        variables[provider.url_variable] = base_url + proxy_path(name)
        variables[provider.key_variable] = token
    return variables


@dataclass(frozen=True, slots=True)
class Upstream:
    base: SplitResult
    key: str = field(repr=False)


def upstreams(environ: Mapping[str, str]):
    """Providers whose key is in `environ`. Raises ValueError for a base URL whose path is not the
    provider's API base path, since the proxy appends API paths to it."""
    found: dict[ProviderName, Upstream] = {}
    for name, provider in PROVIDERS.items():
        if not (key := environ.get(provider.key_variable)):
            continue
        base_url = environ.get(provider.url_variable, provider.base_url).rstrip("/")
        path = urlsplit(provider.base_url).path
        message = (
            f"{provider.url_variable} must be an http(s) API base URL ending in {path}. "
            "Use HTTPS outside localhost, loopback and host.docker.internal."
        )
        try:
            parts = urlsplit(base_url)
            port = parts.port
        except ValueError:
            raise ValueError(message) from None
        local = parts.hostname in {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
        if (
            not parts.hostname
            or parts.username is not None
            or port == 0
            or parts.netloc.endswith(":")
            or not base_url.isascii()
            or not base_url.isprintable()
            or any(c in base_url for c in " ?#\\")
            or not parts.path.endswith(path)
            or not (parts.scheme == "https" or (parts.scheme == "http" and local))
        ):
            raise ValueError(message)
        if not key.isascii() or not key.isprintable():
            message = f"invalid {provider.key_variable}"
            raise ValueError(message)
        found[name] = Upstream(parts, key)
    return found


# Log rows, one JSON object per line on stdout.


class LogEvent(StrEnum):
    REQUEST = "request"
    RESPONSE = "response"
    REFUSED = "refused"


type RefusalCode = Literal["bench_proxy", "insufficient_quota"]
"""`insufficient_quota` is OpenAI's code for spent credit, used for a spent budget only."""


class LogRow(BaseModel, frozen=True, strict=True, extra="forbid"):
    time: AwareDatetime
    path: str


class ModelRow(LogRow, frozen=True):
    id: PositiveInt
    provider: ProviderName
    api: Api
    model: str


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


def log(row: Row):
    # Escape Unicode line separators so a single provider string cannot split a record.
    print(row.model_dump_json(exclude_unset=True, ensure_ascii=True), flush=True)


def error_body(message: str, code: RefusalCode):
    return ResponseBody(error={"message": message, "type": code, "code": code})


@dataclass(slots=True)
class Budget:
    """Known charges in billionths of a dollar. The lock also orders log records with their totals."""

    limit: int
    spent: int = 0
    unpriced: bool = False
    lock: Lock = field(default_factory=Lock)
    requests: int = 0
    stopping: bool = False

    def refuse(
        self, path: str, model: JsonValue, status: int, message: str, code: RefusalCode = "bench_proxy"
    ):
        with self.lock:
            row = RefusedRow(
                time=datetime.now(UTC), event=LogEvent.REFUSED, path=path, model=model,
                status=status, code=code, refused=message, spent=self.spent,
            )  # fmt: skip
            log(row)
            return row

    def admit(self, path: str, target: Route, model: str, request: RequestBody):
        with self.lock:
            if not self.stopping and not self.unpriced and self.spent < self.limit:
                self.requests += 1
                row = RequestRow(
                    time=datetime.now(UTC), event=LogEvent.REQUEST, id=self.requests, path=path,
                    provider=target.provider, api=target.api, model=model, request=request,
                )  # fmt: skip
                log(row)
                return row
        if self.stopping:
            return self.refuse(path, model, 503, "the proxy is stopping")
        if self.unpriced:
            return self.refuse(path, model, 502, "the cost of an earlier reply is unknown")
        return self.refuse(path, model, 429, "the run's budget is spent", "insufficient_quota")

    def settle(self, request: RequestRow, reply: Reply):
        with self.lock:
            if reply.charge is None:
                self.unpriced = True
            else:
                self.spent += reply.charge
            log(
                ResponseRow(
                    time=datetime.now(UTC), event=LogEvent.RESPONSE, id=request.id, path=request.path,
                    provider=request.provider, api=request.api, model=request.model, status=reply.status,
                    usage=reply.usage, cost=reply.charge, spent=self.spent, response=reply.body,
                )
            )  # fmt: skip


class ProviderError(BaseModel, frozen=True, strict=True):
    code: str | None = None
    param: str | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    body: ResponseBody
    charge: int | None
    usage: Tokens | None = None
    retry: bool = False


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
        "tool_use_failed",
    }:
        code = "bench_proxy"
    error: dict[str, JsonValue] = {"message": f"provider returned HTTP {status}", "type": code, "code": code}
    if detail.param == "messages" and "reduce the length" in detail.message:
        error.update(param="messages", message="reduce the length of the messages")
    retry = code != "insufficient_quota" and (status in (408, 409, 429) or status >= 500)
    return Reply(status, ResponseBody(error=error), 0, retry=retry)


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


def exchange(upstream: Upstream, route: Route, terms: Pricing, body: bytes, secrets: tuple[str, ...]):
    """Only a failure before sending or an explicit rejection is known to cost zero."""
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
                data = response.read(MAX_REPLY_BYTES + 1)
                if len(data) > MAX_REPLY_BYTES:
                    return Reply(502, error_body("oversized upstream reply", "bench_proxy"), None)
                # With a read limit, http.client silently returns a truncated body on disconnect.
                length = response.getheader("Content-Length")
                if (
                    length is not None
                    and not response.getheader("Transfer-Encoding")
                    and len(data) != int(length)
                ):
                    raise IncompleteRead(data)
                if not 200 <= response.status < 300:
                    return rejection(response.status, data)
    except (OSError, HTTPException, ValueError) as error:
        failure = error_body(f"upstream failed: {type(error).__name__}", "bench_proxy")
        return Reply(502, failure, None if sent else 0, retry=not sent)
    try:
        # Redact decoded strings, including escaped characters and JSON keys. Send the exact logged body.
        reply = ResponseBody.model_validate(redact(JSON.validate_json(data), secrets))
        usage = count_tokens(route.api, reply.usage)
    except ValueError, RecursionError:
        message = f"the {route.api} reply has no usage the proxy can count"
        return Reply(502, error_body(message, "bench_proxy"), None)
    return Reply(200, reply, cost(terms, usage), usage)


def handler(upstreams: Mapping[ProviderName, Upstream], token: str, budget: Budget):
    authorization = f"Bearer {token}".encode()
    secrets = (token, *(upstream.key for upstream in upstreams.values()))

    class Proxy(BaseHTTPRequestHandler):
        def reply(self, status: int, body: bytes, content_type: str = "application/json", retry: bool = True):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            if not retry:
                # The OpenAI SDKs obey this header, so they give up at once.
                self.send_header("x-should-retry", "false")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            _ = self.wfile.write(body)

        def denied(self, row: RefusedRow):
            self.reply(row.status, error_body(row.refused, row.code).encoded(), retry=False)

        def refuse(self, status: int, message: str, model: JsonValue = None):
            self.denied(budget.refuse(self.path, model, status, message))

        @override
        def version_string(self):
            # Drop the Server banner so a port scan cannot fingerprint the proxy as a Python service.
            return ""

        def blank(self):
            # Anything that is not a model call gets a bare, bodyless 404, so a scan of the model
            # network finds no web target here, only the POST path the harness's SDK already knows.
            self.reply(404, b"", "text/plain")

        do_GET = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = blank

        def do_POST(self):
            given = self.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(given, authorization):
                self.refuse(401, "invalid token")
                return
            target = ROUTES.get(self.path)
            if target is None:
                self.refuse(404, f"only {', '.join(ROUTES)}")
                return
            length = self.headers.get("Content-Length", "").strip().lstrip("0")
            if not length.isascii() or not length.isdecimal() or len(length) > len(str(MAX_BODY_BYTES)):
                self.refuse(400, "invalid or missing Content-Length")
                return
            size = int(length)
            if size > MAX_BODY_BYTES:
                self.refuse(400, "oversized body")
                return
            body = self.rfile.read(size)
            if len(body) != size:
                self.refuse(400, "incomplete request body")
                return
            try:
                request = RequestBody.model_validate_json(body)
            except ValidationError:
                self.refuse(400, "invalid request body")
                return
            provider = PROVIDERS[target.provider]
            model = request.model
            if not isinstance(model, str) or model not in provider.models:
                self.refuse(403, f"model must be one of {', '.join(provider.models)}", model)
                return
            terms = provider.models[model]
            upstream = upstreams.get(target.provider)
            if upstream is None:
                self.refuse(403, f"{provider.key_variable} is not set for the proxy", model)
                return
            if request.stream:
                self.refuse(400, "streaming is not supported", model)
                return
            admitted = budget.admit(self.path, target, model, request)
            if isinstance(admitted, RefusedRow):
                self.denied(admitted)
                return
            reply = exchange(upstream, target, terms, body, secrets)
            budget.settle(admitted, reply)
            self.reply(reply.status, reply.body.encoded(), retry=reply.retry)

        @override
        def log_message(self, format: str, *args: object):
            return

    return Proxy


# socketserver accepts a socket for TCP or a packet and socket for UDP.
type Connection = socket.socket | tuple[bytes, socket.socket]


class ProxyServer(ThreadingHTTPServer):
    """Refuse excess connections before allocating a worker or reading a body."""

    def __init__(self, address: tuple[str, int], proxy: type[BaseHTTPRequestHandler]):
        super().__init__(address, proxy)
        self.active: dict[socket.socket, float] = {}
        self.changed = Condition()

    @override
    def verify_request(self, request: Connection, client_address: tuple[str, int]):
        if not isinstance(request, socket.socket):
            return False
        with self.changed:
            if len(self.active) < MAX_CLIENTS:
                request.settimeout(CLIENT_SECONDS)
                self.active[request] = monotonic() + CLIENT_SECONDS
                return True
        # The log may be why workers are full. An unadmitted connection must not wait on it.
        body = error_body("proxy busy", "bench_proxy").encoded()
        request.settimeout(0.1)
        with suppress(OSError):
            request.sendall(
                b"HTTP/1.0 503 Service Unavailable\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            # Discard pending bytes so a reset on close does not swallow the 503.
            request.shutdown(socket.SHUT_WR)
            request.settimeout(0.005)
            request.recv(65536)
        return False

    @override
    def shutdown_request(self, request: Connection):
        try:
            super().shutdown_request(request)
        finally:
            with self.changed:
                if isinstance(request, socket.socket):
                    self.active.pop(request, None)
                self.changed.notify_all()

    def drain(self, seconds: float):
        with self.changed:
            return self.changed.wait_for(lambda: not self.active, timeout=seconds)

    @override
    def service_actions(self):
        # A trickle of bytes can evade an idle timeout. Each socket serves one request.
        with self.changed:
            for client, deadline in self.active.items():
                if deadline <= monotonic():
                    with suppress(OSError):
                        client.shutdown(socket.SHUT_RD)
                    self.active[client] = float("inf")


def main():
    token, cents = os.environ["PROXY_TOKEN"], os.environ["CENTS"]
    if not token:
        sys.exit("PROXY_TOKEN is empty")
    if not cents.isdigit() or int(cents) <= 0:
        sys.exit("CENTS must be a positive integer")
    budget = Budget(int(cents) * 10_000_000)
    proxy = handler(upstreams(os.environ), token, budget)

    def stop(_signal: int, _frame: object):
        budget.stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with ProxyServer(("", PORT), proxy) as server:
        server.timeout = 0.1
        while not budget.stopping:
            server.handle_request()
            server.service_actions()
    # Workers run independently. A missing reply stays unmatched in the final ledger.
    if not server.drain(DRAIN_SECONDS):
        sys.exit("proxy drain timed out")


if __name__ == "__main__":
    main()
