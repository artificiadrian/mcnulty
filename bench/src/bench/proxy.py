"""Model proxy: forwards a harness's model calls to the provider with the real key and enforces the run's
budget.

Routes by path prefix. The harness gets `<PROVIDER>_BASE_URL=http://<proxy>/<provider><base path>`, such as
`http://model-proxy:8000/groq/openai/v1`, and the proxy forwards `<path>` under it to the provider's API base
URL. Model names pass through unchanged.

Stdlib only; runs alone in a container. The harness holds a per-run token, never the key. Each request is
logged to stdout as JSON when it arrives and when it is answered, with both bodies.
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


# APIs


class Api(StrEnum):
    RESPONSES = "responses"
    CHAT = "chat"


@dataclass(frozen=True, slots=True)
class Tokens:
    inputs: int
    cached: int
    written: int
    outputs: int
    """Includes reasoning tokens."""


def tokens(inputs: object, outputs: object, details: object):
    details = details if isinstance(details, dict) else {}
    # Missing or null cache counts mean zero.
    cached, written = details.get("cached_tokens") or 0, details.get("cache_write_tokens") or 0
    return Tokens(int(inputs), int(cached), int(written), int(outputs))  # pyright: ignore[reportArgumentType]


def count_tokens(api: Api, usage: Mapping[str, object]):
    if api is Api.RESPONSES:
        return tokens(usage["input_tokens"], usage["output_tokens"], usage.get("input_tokens_details"))
    return tokens(usage["prompt_tokens"], usage["completion_tokens"], usage.get("prompt_tokens_details"))


# Providers


@dataclass(frozen=True, slots=True)
class Terms:
    prices: tuple[int, int, int, int]
    """Billionths of a USD per token: input, cached input, cache write, output."""
    long_context: int | None = None
    """Input tokens above which input costs 2x and output 1.5x."""


@dataclass(frozen=True, slots=True)
class Provider:
    base_url: str
    """API base URL, the one each path in `paths` hangs off."""
    key_variable: str
    url_variable: str
    """Holds an API base URL. In Bench's environment it overrides `base_url`; in the harness it points at
    the proxy."""
    paths: Mapping[str, Api | None]
    """Allowed paths under the API base URL. None means forwarded without charge."""
    models: Mapping[str, Terms]
    """Keyed by the provider's model name."""


class ProviderName(StrEnum):
    OPENAI = "openai"
    GROQ = "groq"


PROVIDERS = {
    ProviderName.OPENAI: Provider(
        base_url="https://api.openai.com/v1",
        key_variable="OPENAI_API_KEY",
        url_variable="OPENAI_BASE_URL",
        paths={"/responses": Api.RESPONSES, "/responses/input_tokens": None},
        models={"gpt-6-luna": Terms((100, 10, 125, 500), long_context=272_000)},
    ),
    ProviderName.GROQ: Provider(
        base_url="https://api.groq.com/openai/v1",
        key_variable="GROQ_API_KEY",
        url_variable="GROQ_BASE_URL",
        paths={"/chat/completions": Api.CHAT},
        # No cache writes, so the write price equals the input price.
        models={"openai/gpt-oss-120b": Terms((150, 75, 150, 600))},
    ),
}


def proxy_path(name: ProviderName):
    """Path of the provider's API base URL on the proxy: the provider's name plus its real base path."""
    return f"/{name}{urlsplit(PROVIDERS[name].base_url).path}"


@dataclass(frozen=True, slots=True)
class Route:
    provider: ProviderName
    path: str
    """Path under the provider's API base URL."""
    api: Api | None


def route(path: str):
    for name, provider in PROVIDERS.items():
        rest = path.removeprefix(proxy_path(name))
        if rest != path and rest in provider.paths:
            return Route(name, rest, provider.paths[rest])
    return None


def cost(terms: Terms, tokens: Tokens):
    """Billionths of a USD."""
    input_rate, cached_rate, write_rate, output_rate = terms.prices
    fresh = tokens.inputs - tokens.cached - tokens.written
    input_cost = input_rate * fresh + cached_rate * tokens.cached + write_rate * tokens.written
    if terms.long_context is not None and tokens.inputs > terms.long_context:
        return 2 * input_cost + tokens.outputs * output_rate * 3 // 2
    return input_cost + tokens.outputs * output_rate


def harness_variables(base_url: str, token: str):
    """Environment that points each provider's SDK at the proxy at `base_url`."""
    variables: dict[str, str] = {}
    for name, provider in PROVIDERS.items():
        variables[provider.url_variable] = base_url + proxy_path(name)
        variables[provider.key_variable] = token
    return variables


@dataclass(frozen=True, slots=True)
class Upstream:
    base_url: str
    key: str


def upstreams(environ: Mapping[str, str]):
    """Providers whose key is in `environ`. Raises ValueError for a base URL whose path is not the
    provider's API base path, since the proxy appends API paths to it."""
    found: dict[ProviderName, Upstream] = {}
    for name, provider in PROVIDERS.items():
        if not (key := environ.get(provider.key_variable)):
            continue
        base_url = (environ.get(provider.url_variable) or provider.base_url).rstrip("/")
        parts, path = urlsplit(base_url), urlsplit(provider.base_url).path
        if parts.scheme not in {"http", "https"} or not parts.path.endswith(path):
            message = f"{provider.url_variable} must be an http(s) API base URL ending in {path}"
            raise ValueError(message)
        found[name] = Upstream(base_url, key)
    return found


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
            target = route(self.path)
            if target is None:
                paths = [f"/{name}{path}" for name, provider in PROVIDERS.items() for path in provider.paths]
                self.refuse(404, f"only {', '.join(paths)}")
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
            provider = PROVIDERS[target.provider]
            model = request.get("model") if isinstance(request, dict) else None
            if not isinstance(model, str) or model not in provider.models:
                self.refuse(403, f"model must be one of {', '.join(provider.models)}", model)
                return
            terms = provider.models[model]
            upstream = upstreams.get(target.provider)
            if upstream is None:
                self.refuse(403, f"{provider.key_variable} is not set for the proxy", model)
                return
            if request.get("stream"):
                self.refuse(400, "streaming is not supported", model)
                return
            if budget.spent >= budget.limit:
                # OpenAI's code for spent credit. Harnesses treat it as a cost limit.
                self.refuse(429, "the run's budget is spent", model, "insufficient_quota")
                return
            self.forward(target, model, terms, upstream, body, request)

        def forward(
            self, target: Route, model: str, terms: Terms, upstream: Upstream, body: bytes, request: object
        ):
            number = next(ids)
            log(
                event="request", id=number, path=self.path, provider=target.provider, api=target.api,
                model=model, request=request,
            )  # fmt: skip
            base = urlsplit(upstream.base_url)
            connection_type = HTTPSConnection if base.scheme == "https" else HTTPConnection
            connection = connection_type(base.netloc, timeout=UPSTREAM_SECONDS)
            headers = {"Authorization": f"Bearer {upstream.key}", "Content-Type": "application/json"}
            try:
                connection.request("POST", base.path.rstrip("/") + target.path, body, headers)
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
            if target.api is not None and response.status == 200:
                usage = reply.get("usage") if isinstance(reply, dict) else None
                try:
                    charge = cost(terms, count_tokens(target.api, usage)) if isinstance(usage, dict) else None
                except KeyError, TypeError, ValueError:
                    charge = None
            with budget.lock:
                budget.spent += charge or 0
                spent = budget.spent
            log(
                event="response", id=number, path=self.path, provider=target.provider, api=target.api,
                model=model, status=response.status, usage=usage if charge is not None else None,
                cost=charge or 0, spent=spent, response=reply,
            )  # fmt: skip
            if charge is None:
                # A reply the budget cannot count must not reach the harness.
                self.refuse(502, f"the {target.api} reply has no usage the proxy can count", model)
                return
            self.reply(response.status, data, response.getheader("Content-Type", "application/json"))

        @override
        def log_message(self, format: str, *args: object):
            return

    return Proxy


def log(**row: object):
    print(json.dumps({"time": datetime.now(UTC).isoformat(), **row}), flush=True)


def main():
    budget = Budget(int(os.environ["CENTS"]) * 10_000_000)
    proxy = handler(upstreams(os.environ), os.environ["PROXY_TOKEN"], budget)
    with ThreadingHTTPServer(("", PORT), proxy) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
