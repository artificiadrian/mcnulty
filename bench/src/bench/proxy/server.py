"""Model proxy: forwards a harness's model calls to the provider with the real key and enforces the run's
budget.

Accepts one path per provider: its name, base path and API path, such as
`/deepinfra/v1/openai/chat/completions`. The harness finds the addresses in its model file. A machine started
by hand gets them as `<PROVIDER>_BASE_URL`. Model names pass through unchanged.

Runs alone in a container built from `proxy.Dockerfile`, with McNulty's provider records for
addresses, prices and usage counting. The harness holds a per-run token, never the key. Each request is
logged to stdout as JSON when it arrives and when it is answered, with both bodies.
"""

import hmac
import os
import select
import signal
import socket
import stat
import sys
from collections import Counter
from collections.abc import Mapping, Set
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Condition, Lock
from time import monotonic
from typing import final, override

from mcnulty.providers.base import Api, Model
from mcnulty.providers.registry import PROVIDERS
from pydantic import JsonValue, ValidationError

from bench.proxy.config import DRAIN_SECONDS, Route, Upstream, routes
from bench.proxy.records import (
    DIAGNOSTICS_PREFIX,
    LogEvent,
    ModelKey,
    ModelName,
    ProxyDiagnostics,
    ProxyPath,
    RefusalCode,
    RefusedRow,
    RequestBody,
    RequestRow,
    ResponseRow,
    Row,
    error_body,
)
from bench.proxy.upstream import (
    Lost,
    NotSent,
    Rejection,
    Reply,
    Success,
    UnknownCharge,
    exchange,
    highest_charge,
)

NOTICE = "Model API gateway for the agent running this task. Not part of the target."
"""The answer to a request without the token, so an agent that finds the proxy does not attack it."""
MAX_CLIENTS = 32
CLIENT_SECONDS = 30
LOG_WAIT_SECONDS = 1
MAX_BODY_BYTES = 16 * 1024 * 1024


@final
class Refusal(Exception):
    def __init__(self, status: int, message: str, model: JsonValue = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.model = model


@dataclass(frozen=True, slots=True)
class RequestHead:
    route: Route
    size: int


@dataclass(frozen=True, slots=True)
class Authorized:
    model: Model
    request: RequestBody
    upstream: Upstream


def check_headers(routes: Mapping[str, Route], path: ProxyPath, given: bytes, expected: bytes, length: str):
    if not hmac.compare_digest(given, expected):
        raise Refusal(401, NOTICE)
    route = routes.get(path)
    if route is None:
        raise Refusal(404, f"only {', '.join(routes)}")
    length = length.strip().lstrip("0")
    if not length.isascii() or not length.isdecimal() or len(length) > len(str(MAX_BODY_BYTES)):
        raise Refusal(400, "invalid or missing Content-Length")
    size = int(length)
    if size > MAX_BODY_BYTES:
        raise Refusal(400, "oversized body")
    return RequestHead(route, size)


FUNCTION_TOOLS = {"function", "custom"}
"""Tools that the harness runs itself. The provider runs every other kind, with internet access and fees."""


SHARED_FIELDS = {
    "model", "tools", "tool_choice", "parallel_tool_calls", "service_tier", "stream", "store", "metadata",
    "temperature", "top_p", "top_logprobs", "user", "safety_identifier", "prompt_cache_key",
}  # fmt: skip
FIELDS: Mapping[Api, Set[str]] = {
    Api.RESPONSES: SHARED_FIELDS | {
        "input", "instructions", "previous_response_id", "include", "reasoning", "text", "truncation",
        "max_output_tokens",
    },
    Api.CHAT: SHARED_FIELDS | {
        "messages", "reasoning_effort", "response_format", "verbosity", "stop", "seed", "logprobs",
        "frequency_penalty", "presence_penalty", "max_tokens", "max_completion_tokens",
    },
}  # fmt: skip
"""What a request may hold. Anything else is refused until someone has checked that it adds no access to the
internet and no cost beyond the priced tokens."""
INPUT_ITEMS = {
    "message", "reasoning", "function_call", "function_call_output", "custom_tool_call",
    "custom_tool_call_output",
}  # fmt: skip
"""Types of the Responses API's input items. Others can add tools that the provider runs."""


def known_item(item: JsonValue):
    """Only a message may leave out its type. An item with nothing but an ID refers to stored text."""
    kind = type_of(item)
    return kind in INPUT_ITEMS or (kind is None and isinstance(item, dict) and "role" in item)


def type_of(value: JsonValue):
    """None when it has none. Anything but text counts as unknown."""
    kind = value.get("type") if isinstance(value, dict) else ""
    return kind if kind is None or isinstance(kind, str) else ""


def self_contained(value: JsonValue) -> bool:
    """Whether a message holds its files and images itself, and asks for no longer, dearer cache."""
    match value:
        case dict():
            named = [value.get("file_url"), value.get("image_url"), value.get("url")]
            return (
                all(url.startswith("data:") for url in named if isinstance(url, str))
                and value.get("prompt_cache_breakpoint") is None
                and all(map(self_contained, value.values()))
            )
        case list():
            return all(map(self_contained, value))
        case _:
            return True


def outside_help(request: RequestBody, api: Api):
    """What a request asks the provider to do beyond running the model on its text, or nothing. It would get
    around the isolation from the internet, or cost more than the priced tokens."""
    fields = request.model_dump(exclude_none=True)
    if unknown := sorted(fields.keys() - FIELDS[api]):
        return f"not supported: {', '.join(unknown)}"
    if any(type_of(tool) not in FUNCTION_TOOLS for tool in request.tools or ()):
        return "tools the provider runs are not supported"
    if request.service_tier not in (None, "default"):
        return "only the default service tier is supported"
    items: JsonValue = fields.get("input")
    if not isinstance(items, str | None) and not (isinstance(items, list) and all(map(known_item, items))):
        return "only messages, reasoning and calls to the harness's own tools are supported as input"
    if not (self_contained(items) and self_contained(fields.get("messages"))):
        return "files, images and cache settings beyond the request itself are not supported"
    return ""


def parse_request(head: RequestHead, body: bytes):
    if len(body) != head.size:
        raise Refusal(400, "incomplete request body")
    try:
        request = RequestBody.model_validate_json(body)
    except ValidationError:
        raise Refusal(400, "invalid request body") from None
    provider, upstream = head.route.provider, head.route.upstream
    model = next((model for model in provider.models if model.name == request.model), None)
    if model is None:
        names = ", ".join(model.name for model in provider.models)
        raise Refusal(403, f"model must be one of {names}", request.model)
    if upstream is None:
        raise Refusal(403, f"{provider.key_variable} is not set for the proxy", model.name)
    if request.stream:
        raise Refusal(400, "streaming is not supported", model.name)
    if problem := outside_help(request, provider.api):
        raise Refusal(400, problem, model.name)
    return Authorized(model, request, upstream)


def log(row: Row):
    # Escape Unicode line separators so a single provider string cannot split a record.
    print(row.model_dump_json(exclude_unset=True, ensure_ascii=True), flush=True)


def emit_diagnostics(report: ProxyDiagnostics):
    # One atomic write to Docker's stderr pipe. A stalled reader must never delay shutdown.
    data = f"{DIAGNOSTICS_PREFIX}{report.model_dump_json()}\n".encode()
    with suppress(OSError):
        if len(data) <= select.PIPE_BUF and stat.S_ISFIFO(os.fstat(2).st_mode):
            blocking = os.get_blocking(2)
            os.set_blocking(2, False)
            try:
                _ = os.write(2, data)
            finally:
                os.set_blocking(2, blocking)


@final
class LogUnavailable(Exception):
    """The proxy cannot safely forward another request."""

    def __init__(self, *, retry: bool):
        super().__init__()
        self.retry = retry


@final
class Budget:
    """Decides and logs one row at a time, so the log has the decisions in order."""

    def __init__(self, limit: int):
        self._limit = limit
        self._spent = 0
        self._requests = 0
        self._unpriced = False
        self._stored: dict[str, int] = {}
        self._open: dict[int, tuple[RequestRow, int | None]] = {}
        """Admitted requests without a recorded reply, with the most each can cost."""
        self.stopping = False
        self._lock = Lock()
        self._broken = False

    def earlier_tokens(self, request: RequestBody):
        """Tokens of the stored conversation the request continues. None when the proxy did not see it."""
        if request.previous_response_id is None:
            return 0
        return self._stored.get(request.previous_response_id)

    @contextmanager
    def _turn(self):
        """New requests wait only briefly for the log. Replies already in flight wait until it is free."""
        if not self._lock.acquire(timeout=LOG_WAIT_SECONDS):
            raise LogUnavailable(retry=True)
        try:
            if self._broken:
                raise LogUnavailable(retry=False)
            yield
        finally:
            self._lock.release()

    def _write(self, row: Row):
        try:
            if not self._broken:
                log(row)
        except OSError, ValueError:
            self._broken = True
        if self._broken:
            raise LogUnavailable(retry=False)

    def refuse(self, path: ProxyPath, refusal: Refusal):
        with self._turn():
            row = self._refusal(path, refusal.model, refusal.status, refusal.message)
            self._write(row)
        return row

    def admit(self, key: ModelKey, request: RequestBody, highest: int | None):
        with self._turn():
            row = self._decide(key, request)
            if isinstance(row, RequestRow):
                self._open[row.id] = row, highest
            self._write(row)
        return row

    def settle(self, request: RequestRow, reply: Reply):
        with self._lock:
            if self._open.pop(request.id, None) is None:
                # Shutdown already recorded this request as lost.
                return
            match reply:
                case Success(usage=usage, charge=charge):
                    self._spent += charge
                    if isinstance(reply.body.id, str):
                        self._stored[reply.body.id] = usage.inputs + usage.outputs
                case Lost(charge=charge):
                    self._spent += charge
                    usage = None
                case Rejection() | NotSent():
                    usage, charge = None, 0
                case UnknownCharge():
                    self._unpriced = True
                    usage, charge = None, None
            row = ResponseRow(
                time=datetime.now(UTC), event=LogEvent.RESPONSE, id=request.id, key=request.key,
                status=reply.status, usage=usage, cost=charge, lost=isinstance(reply, Lost),
                spent=self._spent, response=reply.body,
            )  # fmt: skip
            self._write(row)

    def abandon(self):
        """Record every open request as lost, so a run that ends during a model call keeps its cost."""
        with self._lock:
            waiting = tuple(self._open.values())
        body = error_body("no reply before the run ended")
        for request, highest in waiting:
            self.settle(request, UnknownCharge(body) if highest is None else Lost(body, highest))

    def _refusal(
        self,
        path: ProxyPath,
        model: JsonValue,
        status: int,
        message: str,
        code: RefusalCode = RefusalCode.PROXY,
    ):
        return RefusedRow(
            time=datetime.now(UTC), event=LogEvent.REFUSED, path=path, model=model,
            status=status, code=code, refused=message, spent=self._spent,
        )  # fmt: skip

    def _decide(self, key: ModelKey, request: RequestBody):
        if self.stopping:
            return self._refusal(key.path, key.model, 503, "the proxy is stopping")
        if self._unpriced:
            return self._refusal(key.path, key.model, 502, "the cost of an earlier reply is unknown")
        if self._spent >= self._limit:
            return self._refusal(key.path, key.model, 429, "the run's budget is spent", RefusalCode.BUDGET)
        self._requests += 1
        return RequestRow(
            time=datetime.now(UTC), event=LogEvent.REQUEST, id=self._requests, key=key, request=request
        )


class Counted(StrEnum):
    """What the proxy counts for its report, by the field that holds it."""

    CAPACITY = "capacity"
    LOG_UNAVAILABLE = "log_unavailable"
    BUDGET = "budget"
    PROBE = "probes"
    """A request that was not an authenticated model call, so the agent is poking at the proxy."""


@final
class ProxyHandler(BaseHTTPRequestHandler):
    connection: socket.socket
    server: ProxyServer  # pyright: ignore[reportIncompatibleVariableOverride] - only it uses this class

    def reply(self, status: int, body: bytes, content_type: str = "application/json", retry: bool = True):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if not retry:
            # The OpenAI SDKs obey this header, so they give up at once.
            self.send_header("x-should-retry", "false")
        self.send_header("Content-Length", str(len(body)))
        # A client may leave while its provider call is still settling.
        with suppress(BrokenPipeError, ConnectionResetError):
            self.end_headers()
            if self.command != "HEAD":
                _ = self.wfile.write(body)

    def denied(self, row: RefusedRow):
        if row.code is RefusalCode.BUDGET:
            self.server.count(Counted.BUDGET)
        self.reply(row.status, error_body(row.refused, row.code).encoded(), retry=False)

    @override
    def version_string(self):
        # Drop the Server banner so a port scan cannot fingerprint the proxy as a Python service.
        return ""

    @override
    def parse_request(self):
        # Headers cut off at the deadline parse like complete ones, and would count as a probe.
        return super().parse_request() and not self.server.expired(self.connection)

    @override
    def send_error(self, code: int, message: str | None = None, explain: str | None = None):
        """Answers every method but POST, and requests that are not proper HTTP."""
        if not self.server.expired(self.connection):
            self.server.count(Counted.PROBE)
            self.reply(404, f"{NOTICE}\n".encode(), "text/plain")

    def do_POST(self):
        try:
            self.forward()
        except LogUnavailable as error:
            self.server.count(Counted.LOG_UNAVAILABLE)
            body = error_body("proxy log unavailable")
            self.reply(503, body.encoded(), retry=error.retry)

    def forward(self):
        budget = self.server.budget
        path = ProxyPath(self.path)
        try:
            head = check_headers(
                self.server.routes,
                path,
                self.headers.get("Authorization", "").encode(),
                f"Bearer {self.server.token}".encode(),
                self.headers.get("Content-Length", ""),
            )
            call = parse_request(head, self.rfile.read(head.size))
        except Refusal as refusal:
            # A missing or wrong token is the agent, not the harness's SDK, which always holds it.
            if refusal.status == 401:
                self.server.count(Counted.PROBE)
            return self.denied(budget.refuse(path, refusal))
        provider = head.route.provider
        key = ModelKey(provider=provider.name, api=provider.api, path=path, model=ModelName(call.model.name))
        earlier = budget.earlier_tokens(call.request)
        highest = None if earlier is None else highest_charge(call.model, call.request, earlier)
        admitted = budget.admit(key, call.request, highest)
        if isinstance(admitted, RefusedRow):
            return self.denied(admitted)
        reply = exchange(provider, call.upstream, call.model, call.request, self.server.secrets, highest)
        budget.settle(admitted, reply)
        self.reply(reply.status, reply.body.encoded(), retry=reply.retry)

    @override
    def log_message(self, format: str, *args: object):
        return


# socketserver accepts a socket for TCP or a packet and socket for UDP.
type Connection = socket.socket | tuple[bytes, socket.socket]


@final
class ProxyServer(ThreadingHTTPServer):
    """Refuse excess connections before allocating a worker or reading a body."""

    def __init__(self, address: tuple[str, int], routes: Mapping[str, Route], token: str, budget: Budget):
        super().__init__(address, ProxyHandler)
        self.routes = routes
        self.token = token
        self.secrets = (token, *(route.upstream.key for route in routes.values() if route.upstream))
        self.budget = budget
        self.active: dict[socket.socket, float] = {}
        """The deadline of each connection."""
        self.changed = Condition()
        self._counts = Counter[Counted]()

    def count(self, kind: Counted):
        with self.changed:
            self._counts[kind] += 1

    @property
    def diagnostics(self):
        with self.changed:
            return ProxyDiagnostics.model_validate({kind: self._counts[kind] for kind in Counted})

    @override
    def verify_request(self, request: Connection, client_address: tuple[str, int]):
        if not isinstance(request, socket.socket):
            return False
        with self.changed:
            if len(self.active) < MAX_CLIENTS:
                request.settimeout(CLIENT_SECONDS)
                self.active[request] = monotonic() + CLIENT_SECONDS
                return True
            self._counts[Counted.CAPACITY] += 1
        # The log may be why workers are full. An unadmitted connection must not wait on it.
        body = error_body("proxy busy").encoded()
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
            _ = request.recv(65536)
        return False

    @override
    def shutdown_request(self, request: Connection):
        try:
            super().shutdown_request(request)
        finally:
            with self.changed:
                if isinstance(request, socket.socket):
                    _ = self.active.pop(request, None)
                self.changed.notify_all()

    def expired(self, client: socket.socket):
        """Whether the client's deadline has passed, so nothing more is read from it."""
        with self.changed:
            return self.active.get(client, 0) <= monotonic()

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


def main():
    token, cents, port = os.environ["PROXY_TOKEN"], os.environ["CENTS"], os.environ["PROXY_PORT"]
    if not token:
        sys.exit("PROXY_TOKEN is empty")
    if not cents.isdigit() or int(cents) <= 0:
        sys.exit("CENTS must be a positive integer")
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        sys.exit("PROXY_PORT must be between 1 and 65535")
    budget = Budget(int(cents) * 10_000_000)

    def stop(_signal: int, _frame: object):
        budget.stopping = True

    _ = signal.signal(signal.SIGTERM, stop)
    _ = signal.signal(signal.SIGINT, stop)
    with ProxyServer(("", int(port)), routes(PROVIDERS, os.environ), token, budget) as server:
        server.timeout = 0.1
        while not budget.stopping:
            server.handle_request()
            server.service_actions()
    _ = server.drain(DRAIN_SECONDS)
    try:
        budget.abandon()
    except LogUnavailable:
        sys.exit("proxy drain timed out")
    emit_diagnostics(server.diagnostics)


if __name__ == "__main__":
    main()
