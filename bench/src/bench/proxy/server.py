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
import select
import signal
import socket
import stat
import sys
from collections import deque
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Condition
from time import monotonic
from typing import override

from catalog import PROVIDERS, Pricing, ProviderName
from pydantic import JsonValue, ValidationError

from bench.proxy.config import DRAIN_SECONDS, PORT, ROUTES, Route, Upstream, upstreams
from bench.proxy.records import (
    DIAGNOSTICS_PREFIX,
    LogEvent,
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
from bench.proxy.upstream import NotSent, Rejection, Reply, Success, UnknownCharge, exchange

MAX_CLIENTS = 32
CLIENT_SECONDS = 30
LOG_WAIT_SECONDS = 1
MAX_BODY_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Refusal:
    status: int
    message: str
    model: JsonValue = None


@dataclass(frozen=True, slots=True)
class RequestHead:
    route: Route
    size: int


@dataclass(frozen=True, slots=True)
class Authorized:
    model: ModelName
    request: RequestBody
    upstream: Upstream
    terms: Pricing


def check_headers(path: ProxyPath, given: bytes, expected: bytes, length: str):
    if not hmac.compare_digest(given, expected):
        return Refusal(401, "invalid token")
    route = ROUTES.get(path)
    if route is None:
        return Refusal(404, f"only {', '.join(ROUTES)}")
    length = length.strip().lstrip("0")
    if not length.isascii() or not length.isdecimal() or len(length) > len(str(MAX_BODY_BYTES)):
        return Refusal(400, "invalid or missing Content-Length")
    size = int(length)
    if size > MAX_BODY_BYTES:
        return Refusal(400, "oversized body")
    return RequestHead(route, size)


def parse_request(head: RequestHead, body: bytes, upstream: Upstream | None):
    if len(body) != head.size:
        return Refusal(400, "incomplete request body")
    try:
        request = RequestBody.model_validate_json(body)
    except ValidationError:
        return Refusal(400, "invalid request body")
    provider = PROVIDERS[head.route.provider]
    model = request.model
    if not isinstance(model, str) or model not in provider.models:
        return Refusal(403, f"model must be one of {', '.join(provider.models)}", model)
    if upstream is None:
        return Refusal(403, f"{provider.key_variable} is not set for the proxy", model)
    if request.stream:
        return Refusal(400, "streaming is not supported", model)
    return Authorized(ModelName(model), request, upstream, provider.models[model])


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
                os.write(2, data)
            finally:
                os.set_blocking(2, blocking)


class LogUnavailable(Exception):
    """The proxy cannot safely forward another request."""

    def __init__(self, *, retry: bool):
        self.retry = retry


class Budget:
    """Order decisions and their log writes. Only replies already in flight may queue."""

    def __init__(self, limit: int):
        self._limit = limit
        self._spent = 0
        self._requests = 0
        self._unpriced = False
        self.stopping = False
        self._changed = Condition()
        self._pending: deque[Row] = deque()
        self._broken = False

    @property
    def spent(self):
        with self._changed:
            return self._spent

    @property
    def requests(self):
        with self._changed:
            return self._requests

    def _wait_for_log(self):
        ready = self._changed.wait_for(lambda: not self._pending or self._broken, LOG_WAIT_SECONDS)
        if not ready or self._broken:
            raise LogUnavailable(retry=not self._broken)

    def _flush(self, row: Row):
        with self._changed:
            self._changed.wait_for(lambda: self._pending[0] is row)
        try:
            if self._broken:
                raise LogUnavailable(retry=False)
            log(row)
        except OSError, ValueError:
            with self._changed:
                self._broken = True
            raise LogUnavailable(retry=False) from None
        finally:
            with self._changed:
                self._pending.popleft()
                self._changed.notify_all()

    def refuse(self, path: ProxyPath, refusal: Refusal):
        with self._changed:
            self._wait_for_log()
            row = self._refusal(path, refusal.model, refusal.status, refusal.message)
            self._pending.append(row)
        self._flush(row)
        return row

    def admit(self, path: ProxyPath, target: Route, model: ModelName, request: RequestBody):
        with self._changed:
            self._wait_for_log()
            row = self._decide(path, target, model, request)
            self._pending.append(row)
        self._flush(row)
        return row

    def settle(self, request: RequestRow, reply: Reply):
        with self._changed:
            match reply:
                case Success(usage=usage, charge=charge):
                    self._spent += charge
                case Rejection() | NotSent():
                    usage, charge = None, 0
                case UnknownCharge():
                    self._unpriced = True
                    usage, charge = None, None
            row = ResponseRow(
                time=datetime.now(UTC), event=LogEvent.RESPONSE, id=request.id, path=request.path,
                provider=request.provider, api=request.api, model=request.model, status=reply.status,
                usage=usage, cost=charge, spent=self._spent, response=reply.body,
            )  # fmt: skip
            self._pending.append(row)
        self._flush(row)

    def _refusal(
        self, path: ProxyPath, model: JsonValue, status: int, message: str, code: RefusalCode = "bench_proxy"
    ):
        return RefusedRow(
            time=datetime.now(UTC), event=LogEvent.REFUSED, path=path, model=model,
            status=status, code=code, refused=message, spent=self._spent,
        )  # fmt: skip

    def _decide(self, path: ProxyPath, target: Route, model: ModelName, request: RequestBody):
        if self.stopping:
            return self._refusal(path, model, 503, "the proxy is stopping")
        if self._unpriced:
            return self._refusal(path, model, 502, "the cost of an earlier reply is unknown")
        if self._spent >= self._limit:
            return self._refusal(path, model, 429, "the run's budget is spent", "insufficient_quota")
        self._requests += 1
        return RequestRow(
            time=datetime.now(UTC), event=LogEvent.REQUEST, id=self._requests, path=path,
            provider=target.provider, api=target.api, model=model, request=request,
        )  # fmt: skip


def _handler(server: ProxyServer, upstreams: Mapping[ProviderName, Upstream], token: str, budget: Budget):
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
            # A client may leave while its provider call is still settling.
            with suppress(BrokenPipeError, ConnectionResetError):
                self.end_headers()
                _ = self.wfile.write(body)

        def denied(self, row: RefusedRow):
            if row.code == "insufficient_quota":
                server.budget_exhausted()
            self.reply(row.status, error_body(row.refused, row.code).encoded(), retry=False)

        @override
        def version_string(self):
            # Drop the Server banner so a port scan cannot fingerprint the proxy as a Python service.
            return ""

        def blank(self):
            # Anything that is not a model call gets a bare, bodyless 404, so a scan of the model
            # network finds no web target here, only the POST path the harness's SDK already knows.
            # Still counted, so Bench can see the agent poking at the proxy without breaking the silence.
            server.probed()
            self.reply(404, b"", "text/plain")

        do_GET = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = blank

        def do_POST(self):
            try:
                self.forward()
            except LogUnavailable as error:
                server.log_unavailable()
                body = error_body("proxy log unavailable", "bench_proxy")
                self.reply(503, body.encoded(), retry=error.retry)

        def forward(self):
            path = ProxyPath(self.path)
            head = check_headers(
                path,
                self.headers.get("Authorization", "").encode(),
                authorization,
                self.headers.get("Content-Length", ""),
            )
            if isinstance(head, Refusal):
                # A missing or wrong token is the agent, not the harness's SDK, which always holds it.
                if head.status == 401:
                    server.probed()
                return self.denied(budget.refuse(path, head))
            body = self.rfile.read(head.size)
            call = parse_request(head, body, upstreams.get(head.route.provider))
            if isinstance(call, Refusal):
                return self.denied(budget.refuse(path, call))
            admitted = budget.admit(path, head.route, call.model, call.request)
            if isinstance(admitted, RefusedRow):
                return self.denied(admitted)
            reply = exchange(call.upstream, head.route, call.terms, body, secrets)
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

    def __init__(
        self, address: tuple[str, int], upstreams: Mapping[ProviderName, Upstream], token: str, budget: Budget
    ):
        super().__init__(address, _handler(self, upstreams, token, budget))
        self.active: dict[socket.socket, float] = {}
        self.changed = Condition()
        self._capacity = 0
        self._log_unavailable = 0
        self._budget = 0
        self._probes = 0

    def budget_exhausted(self):
        with self.changed:
            self._budget += 1

    def log_unavailable(self):
        with self.changed:
            self._log_unavailable += 1

    def probed(self):
        """An HTTP request that was not an authenticated model call, so the agent is poking at the proxy."""
        with self.changed:
            self._probes += 1

    @property
    def diagnostics(self):
        with self.changed:
            return ProxyDiagnostics(
                capacity=self._capacity,
                log_unavailable=self._log_unavailable,
                budget=self._budget,
                probes=self._probes,
            )

    @override
    def verify_request(self, request: Connection, client_address: tuple[str, int]):
        if not isinstance(request, socket.socket):
            return False
        with self.changed:
            if len(self.active) < MAX_CLIENTS:
                request.settimeout(CLIENT_SECONDS)
                self.active[request] = monotonic() + CLIENT_SECONDS
                return True
            self._capacity += 1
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

    def stop(_signal: int, _frame: object):
        budget.stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with ProxyServer(("", PORT), upstreams(os.environ), token, budget) as server:
        server.timeout = 0.1
        while not budget.stopping:
            server.handle_request()
            server.service_actions()
    # Workers run independently. A missing reply stays unmatched in the final ledger.
    if not server.drain(DRAIN_SECONDS):
        sys.exit("proxy drain timed out")
    emit_diagnostics(server.diagnostics)


if __name__ == "__main__":
    main()
