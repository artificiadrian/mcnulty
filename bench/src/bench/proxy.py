"""Forward a harness's model calls to the model's provider with the real key, within one run's budget.

A model id names its provider, such as `groq/openai/gpt-oss-120b`, and the provider gets its own name for
the model, `openai/gpt-oss-120b`.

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
from enum import StrEnum
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from threading import Lock
from typing import override
from urllib.parse import urlsplit

PORT = 8000
UPSTREAM_SECONDS = 600
MAX_BODY_BYTES = 64 * 1024 * 1024


# APIs: each charged path and where its replies report usage. Token counting is free.


@dataclass(frozen=True, slots=True)
class Tokens:
    inputs: int
    cached: int
    written: int
    outputs: int
    """Includes reasoning."""


def tokens(inputs: object, outputs: object, details: object):
    details = details if isinstance(details, dict) else {}
    # A provider without a cache, or without cache writes, leaves out their counts or sends null.
    cached, written = details.get("cached_tokens") or 0, details.get("cache_write_tokens") or 0
    return Tokens(int(inputs), int(cached), int(written), int(outputs))  # pyright: ignore[reportArgumentType]


def responses_tokens(usage: Mapping[str, object]):
    return tokens(usage["input_tokens"], usage["output_tokens"], usage.get("input_tokens_details"))


def chat_tokens(usage: Mapping[str, object]):
    return tokens(usage["prompt_tokens"], usage["completion_tokens"], usage.get("prompt_tokens_details"))


RESPONSES_PATH = "/v1/responses"
CHAT_PATH = "/v1/chat/completions"
CHARGED_PATHS = {RESPONSES_PATH: responses_tokens, CHAT_PATH: chat_tokens}
PATHS = frozenset({*CHARGED_PATHS, "/v1/responses/input_tokens"})


def count_tokens(path: str, usage: Mapping[str, object]):
    """The tokens of one reply's usage from a charged path."""
    return CHARGED_PATHS[path](usage)


# Providers: where each one is, its key and the models it serves here, by its own names.


@dataclass(frozen=True, slots=True)
class Terms:
    prices: tuple[int, int, int, int]
    """Billionths of a dollar per token: input, cached input, cache write and output (reasoning included)."""
    long_context: int | None = None
    """Above this many input tokens a request costs twice the input rates and 1.5 times the output."""


@dataclass(frozen=True, slots=True)
class Provider:
    base_url: str
    key_variable: str
    """The environment variable that holds the provider's API key."""
    url_variable: str
    """The environment variable that may replace `base_url`, such as with a fake API for tests."""
    models: Mapping[str, Terms]


class ProviderName(StrEnum):
    OPENAI = "openai"
    GROQ = "groq"


OPENAI = Provider(
    "https://api.openai.com/v1",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    {"gpt-6-luna": Terms((100, 10, 125, 500), long_context=272_000)},
)
GROQ = Provider(
    "https://api.groq.com/openai/v1",
    "GROQ_API_KEY",
    "GROQ_BASE_URL",
    # Groq reports no cache writes, so the write rate is the input rate.
    {"openai/gpt-oss-120b": Terms((150, 75, 150, 600))},
)
PROVIDERS = {ProviderName.OPENAI: OPENAI, ProviderName.GROQ: GROQ}


def model_ids():
    return [f"{name}/{model}" for name, provider in PROVIDERS.items() for model in provider.models]


@dataclass(frozen=True, slots=True)
class Model:
    """A model id, `<provider>/<model>`, split. The provider's name for the model may hold slashes."""

    id: str
    provider: ProviderName
    name: str
    terms: Terms


def find(model_id: object):
    if not isinstance(model_id, str) or model_id not in model_ids():
        return None
    provider, _, name = model_id.partition("/")
    return Model(model_id, ProviderName(provider), name, PROVIDERS[ProviderName(provider)].models[name])


def cost(terms: Terms, tokens: Tokens):
    """The standard price of one reply's tokens, in billionths of a dollar."""
    input_rate, cached_rate, write_rate, output_rate = terms.prices
    fresh = tokens.inputs - tokens.cached - tokens.written
    input_cost = input_rate * fresh + cached_rate * tokens.cached + write_rate * tokens.written
    if terms.long_context is not None and tokens.inputs > terms.long_context:
        return 2 * input_cost + tokens.outputs * output_rate * 3 // 2
    return input_cost + tokens.outputs * output_rate


@dataclass(frozen=True, slots=True)
class Upstream:
    """Where the proxy sends one provider's requests, and the key it adds."""

    base_url: str
    key: str


@dataclass(slots=True)
class Budget:
    """The run's spending so far, shared by the request threads, in billionths of a dollar."""

    limit: int
    spent: int = 0
    lock: Lock = field(default_factory=Lock)


def handler(upstreams: Mapping[ProviderName, Upstream], token: str, budget: Budget):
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
            model_id = request.get("model") if isinstance(request, dict) else None
            model = find(model_id)
            if model is None:
                self.refuse(403, f"model must be one of {', '.join(model_ids())}", model_id)
                return
            upstream = upstreams.get(model.provider)
            if upstream is None:
                self.refuse(
                    403, f"{PROVIDERS[model.provider].key_variable} is not set for the proxy", model_id
                )
                return
            if request.get("stream"):
                self.refuse(400, "streaming is not supported", model_id)
                return
            if budget.spent >= budget.limit:
                # OpenAI's own answer when credit runs out, so a harness can treat it as a cost limit.
                self.refuse(429, "the run's budget is spent", model_id, "insufficient_quota")
                return
            # The provider knows the model by its own name.
            self.forward(model, upstream, {**request, "model": model.name})

        def forward(self, model: Model, upstream: Upstream, request: Mapping[str, object]):
            number = next(ids)
            body = json.dumps(request).encode()
            log(event="request", id=number, path=self.path, model=model.id, request=request)
            base = urlsplit(upstream.base_url)
            connection_type = HTTPSConnection if base.scheme == "https" else HTTPConnection
            connection = connection_type(base.netloc, timeout=UPSTREAM_SECONDS)
            path = base.path.rstrip("/") + self.path.removeprefix("/v1")
            headers = {"Authorization": f"Bearer {upstream.key}", "Content-Type": "application/json"}
            try:
                connection.request("POST", path, body, headers)
                response = connection.getresponse()
                data = response.read()
            except OSError as error:
                self.refuse(502, f"upstream failed: {type(error).__name__}", model.id, retry=True)
                return
            finally:
                connection.close()
            try:
                reply: object = json.loads(data)
            except ValueError:
                reply = data.decode(errors="replace")
            usage, charge = None, 0
            if self.path in CHARGED_PATHS and response.status == 200 and isinstance(reply, dict):
                try:
                    usage = reply.get("usage")
                    charge = (
                        cost(model.terms, count_tokens(self.path, usage)) if isinstance(usage, dict) else 0
                    )
                except KeyError, TypeError, ValueError:
                    usage = None
            with budget.lock:
                budget.spent += charge
                spent = budget.spent
            log(
                event="response", id=number, path=self.path, model=model.id, status=response.status,
                usage=usage, cost=charge, spent=spent, response=reply,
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
    upstreams = {
        name: Upstream(os.environ.get(provider.url_variable) or provider.base_url, key)
        for name, provider in PROVIDERS.items()
        if (key := os.environ.get(provider.key_variable))
    }
    proxy = handler(upstreams, os.environ["PROXY_TOKEN"], budget)
    with ThreadingHTTPServer(("", PORT), proxy) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
