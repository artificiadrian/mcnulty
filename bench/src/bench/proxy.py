"""Forward a harness's OpenAI Responses API calls with the real key, within one run's budget.

Runs alone in a container with only the standard library. The harness holds a random token for this run
and never sees the key. Each request is logged on stdout as one JSON line when it arrives and one when it
is answered, with the bodies, so the log is a live record of the run that code in the harness cannot change.
"""

import hmac
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from threading import Lock
from typing import override
from urllib.parse import urlsplit

PORT = 8000
PATHS = frozenset({"/v1/responses", "/v1/responses/input_tokens"})
# Billionths of a dollar per token: input, cached input, cache write and output (reasoning included).
PRICES = {"gpt-6-luna": (100, 10, 125, 500), "openai/gpt-oss-120b": (150, 75, 150, 600)}
# Above this many input tokens a request costs twice the input rates and one and a half times the output.
LONG_CONTEXT = {"gpt-6-luna": 272_000}
UPSTREAM_SECONDS = 600
MAX_BODY_BYTES = 64 * 1024 * 1024


def cost(model: str, usage: Mapping[str, object]):
    """The standard price of one response's usage, in billionths of a dollar."""
    input_rate, cached_rate, write_rate, output_rate = PRICES[model]
    details = usage.get("input_tokens_details")
    details = details if isinstance(details, dict) else {}
    inputs, outputs = int(usage["input_tokens"]), int(usage["output_tokens"])  # pyright: ignore[reportArgumentType]
    cached, written = int(details.get("cached_tokens", 0)), int(details.get("cache_write_tokens", 0))
    input_cost = input_rate * (inputs - cached - written) + cached_rate * cached + write_rate * written
    if model in LONG_CONTEXT and inputs > LONG_CONTEXT[model]:
        return 2 * input_cost + outputs * output_rate * 3 // 2
    return input_cost + outputs * output_rate


@dataclass(slots=True)
class Budget:
    """The run's spending so far, shared by the request threads, in billionths of a dollar."""

    limit: int
    spent: int = 0
    lock: Lock = field(default_factory=Lock)


def handler(key: str, token: str, upstream: str, budget: Budget):
    base = urlsplit(upstream)
    connection_type = HTTPSConnection if base.scheme == "https" else HTTPConnection
    authorization = f"Bearer {token}".encode()
    ids = count(1)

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

        def refuse(
            self,
            status: int,
            message: str,
            model: object = None,
            code: str = "bench_proxy",
            retry: bool = False,
        ):
            log(
                event="refused",
                path=self.path,
                model=model,
                status=status,
                refused=message,
                spent=budget.spent,
            )
            error = {"error": {"message": message, "type": code, "code": code}}
            self.reply(status, json.dumps(error).encode(), retry=retry)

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
            if self.path not in PATHS:
                self.refuse(404, f"only {', '.join(sorted(PATHS))}")
                return
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BODY_BYTES:
                self.refuse(400, "missing or oversized body")
                return
            body = self.rfile.read(size)
            try:
                request = json.loads(body)
            except ValueError:
                self.refuse(400, "body is not JSON")
                return
            model = request.get("model") if isinstance(request, dict) else None
            if model not in PRICES:
                self.refuse(403, f"model must be one of {', '.join(PRICES)}", model)
                return
            if request.get("stream"):
                self.refuse(400, "streaming is not supported", model)
                return
            if budget.spent >= budget.limit:
                # OpenAI's own answer when credit runs out, so a harness can treat it as a cost limit.
                self.refuse(429, "the run's budget is spent", model, "insufficient_quota")
                return
            self.forward(str(model), body, request)

        def forward(self, model: str, body: bytes, request: object):
            number = next(ids)
            log(event="request", id=number, path=self.path, model=model, request=request)
            connection = connection_type(base.netloc, timeout=UPSTREAM_SECONDS)
            path = base.path.rstrip("/") + self.path.removeprefix("/v1")
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            try:
                connection.request("POST", path, body, headers)
                response = connection.getresponse()
                data = response.read()
            except OSError as error:
                self.refuse(502, f"upstream failed: {type(error).__name__}", model, retry=True)
                return
            finally:
                connection.close()
            try:
                reply: object = json.loads(data)
            except ValueError:
                reply = data.decode(errors="replace")
            usage, charge = None, 0
            if self.path == "/v1/responses" and response.status == 200 and isinstance(reply, dict):
                try:
                    usage = reply.get("usage")
                    charge = cost(model, usage) if isinstance(usage, dict) else 0
                except KeyError, TypeError, ValueError:
                    usage = None
            with budget.lock:
                budget.spent += charge
                spent = budget.spent
            log(
                event="response", id=number, path=self.path, model=model, status=response.status, usage=usage,
                cost=charge, spent=spent, response=reply,
            )  # fmt: skip
            self.reply(response.status, data, response.getheader("Content-Type", "application/json"))

        @override
        def log_message(self, format: str, *args: object):
            return

    return Proxy


def log(**row: object):
    print(json.dumps({"time": datetime.now(UTC).isoformat(), **row}), flush=True)


def main():
    budget = Budget(int(os.environ["CENTS"]) * 10_000_000)
    proxy = handler(
        os.environ.get("OPENAI_API_KEY", ""), os.environ["PROXY_TOKEN"], os.environ["UPSTREAM"], budget
    )
    with ThreadingHTTPServer(("", PORT), proxy) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
