"""Model proxy: forwards a harness's model calls to the provider with the real key and enforces the run's
budget.

Accepts one path per provider: its name, base path and API path, such as
`/deepinfra/v1/openai/chat/completions`. The harness finds the addresses in its model file. A machine started
by hand gets them as `<PROVIDER>_BASE_URL`. Model names pass through unchanged.

Runs alone in a container built from `proxy.Dockerfile`, with McNulty's provider records for
addresses, prices and usage counting. The harness holds a per-run token, never the key. Each request is
logged to stdout as JSON when it arrives and when it is answered, with both bodies.
"""

import os
import select
import signal
import socket
import stat
import sys
from collections import Counter
from collections.abc import Mapping
from contextlib import suppress
from enum import StrEnum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Condition
from time import monotonic
from typing import final, override

from mcnulty.providers.registry import PROVIDERS

from bench.proxy.budget import Budget, LogUnavailable
from bench.proxy.config import DRAIN_SECONDS, Route, routes
from bench.proxy.records import (
    DIAGNOSTICS_PREFIX,
    ModelKey,
    ModelName,
    ProxyDiagnostics,
    ProxyPath,
    RefusalCode,
    RefusedRow,
    error_body,
)
from bench.proxy.requests import NOTICE, Refusal, check_headers, parse_request
from bench.proxy.upstream import exchange, highest_charge

MAX_CLIENTS = 32
CLIENT_SECONDS = 30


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


class Counted(StrEnum):
    """What the proxy counts for its report, by the field that holds it."""

    CAPACITY = "capacity"
    LOG_UNAVAILABLE = "log_unavailable"
    BUDGET = "budget"
    RESERVED = "reserved"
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
        match row.code:
            case RefusalCode.BUDGET:
                self.server.count(Counted.BUDGET)
            case RefusalCode.RESERVED:
                self.server.count(Counted.RESERVED)
            case RefusalCode.PROXY:
                pass
        body = error_body(row.refused, row.code)
        self.reply(row.status, body.encoded(), retry=row.code is RefusalCode.RESERVED)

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
