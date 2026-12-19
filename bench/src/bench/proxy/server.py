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
from collections import deque
from collections.abc import Mapping
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException, HTTPSConnection, IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Condition
from time import monotonic
from typing import override

from catalog import PROVIDERS, Pricing, ProviderName, Tokens, cost, count_tokens
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from bench.proxy.config import DRAIN_SECONDS, PORT, ROUTES, Route, Upstream, upstreams
from bench.proxy.records import (
    LogEvent,
    ModelName,
    ProxyPath,
    RefusalCode,
    RefusedRow,
    RequestBody,
    RequestRow,
    ResponseBody,
    ResponseRow,
    Row,
)

UPSTREAM_SECONDS = 600
MAX_CLIENTS = 32
CLIENT_SECONDS = 30
LOG_WAIT_SECONDS = 1
MAX_REPLY_BYTES = 16 * 1024 * 1024
MAX_BODY_BYTES = 64 * 1024 * 1024


def log(row: Row):
    # Escape Unicode line separators so a single provider string cannot split a record.
    print(row.model_dump_json(exclude_unset=True, ensure_ascii=True), flush=True)


def error_body(message: str, code: RefusalCode):
    return ResponseBody(error={"message": message, "type": code, "code": code})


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

    def refuse(self, path: ProxyPath, model: JsonValue, status: int, message: str):
        with self._changed:
            self._wait_for_log()
            row = self._refusal(path, model, status, message)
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
            if reply.charge is None:
                self._unpriced = True
            else:
                self._spent += reply.charge
            row = ResponseRow(
                time=datetime.now(UTC), event=LogEvent.RESPONSE, id=request.id, path=request.path,
                provider=request.provider, api=request.api, model=request.model, status=reply.status,
                usage=reply.usage, cost=reply.charge, spent=self._spent, response=reply.body,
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
                # Without Content-Length, a single large read can allocate the entire reply limit.
                buffer = BytesIO()
                while chunk := response.read(min(65536, MAX_REPLY_BYTES + 1 - buffer.tell())):
                    buffer.write(chunk)
                    if buffer.tell() > MAX_REPLY_BYTES:
                        return Reply(502, error_body("oversized upstream reply", "bench_proxy"), None)
                data = buffer.getvalue()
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
            self.denied(budget.refuse(ProxyPath(self.path), model, status, message))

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
            try:
                self.forward()
            except LogUnavailable as error:
                body = error_body("proxy log unavailable", "bench_proxy")
                self.reply(503, body.encoded(), retry=error.retry)

        def forward(self):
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
            admitted = budget.admit(ProxyPath(self.path), target, ModelName(model), request)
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
