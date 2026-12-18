import json
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from bench.proxy import (
    PROVIDERS,
    Api,
    Budget,
    ProviderName,
    Terms,
    Upstream,
    cost,
    count_tokens,
    handler,
    harness_variables,
    main,
    upstreams,
)
from bench.results import spending
from bench.timeline import Timeline, model_events

USAGE = {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10},
         "output_tokens": 10}  # fmt: skip
RESPONSE_COST = 13_450
CHAT_USAGE = {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 20}, "completion_tokens": 10}
# 80 fresh and 20 cached input tokens and 10 output tokens at Groq's rates.
CHAT_COST = 80 * 150 + 20 * 75 + 10 * 600
RESPONSE = {"output": [], "usage": USAGE}
CHAT_RESPONSE = {"choices": [], "usage": CHAT_USAGE}
seen: list[tuple[str, str | None, str]] = []


class FakeUpstream(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        seen.append((self.path, self.headers.get("Authorization"), request["model"]))
        if request.get("no_usage"):
            body: dict[str, object] = {}
        else:
            body = RESPONSE if self.path.endswith("/responses") else CHAT_RESPONSE
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        _ = self.wfile.write(data)


@contextmanager
def serve(handler_class: type[BaseHTTPRequestHandler]) -> Iterator[int]:
    with ThreadingHTTPServer(("127.0.0.1", 0), handler_class) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def proxy(cents: int, providers: tuple[ProviderName, ...] = tuple(ProviderName)) -> Iterator[int]:
    """A proxy with a key for each of `providers`, all served by one fake upstream."""
    seen.clear()
    with serve(FakeUpstream) as upstream:
        budget = Budget(cents * 10_000_000)
        # Keep each provider's base path, as the real base URLs have.
        base = {ProviderName.OPENAI: "/v1", ProviderName.GROQ: "/openai/v1"}
        upstreams = {
            name: Upstream(f"http://127.0.0.1:{upstream}{base[name]}", f"{name}-key") for name in providers
        }
        with serve(handler(upstreams, "run-token", budget)) as port:
            yield port


def post(
    port: int,
    path: str = "/openai/v1/responses",
    auth: str = "run-token",
    model: str = "gpt-6-luna",
    **body: object,
):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        data = json.dumps({"model": model, **body}).encode()
        headers = {"Authorization": f"Bearer {auth}", "Content-Type": "application/json"}
        connection.request("POST", path, data, headers)
        response = connection.getresponse()
        reply = json.loads(response.read())
        if response.status >= 400:
            assert response.getheader("x-should-retry") == "false"
        return response.status, reply
    finally:
        connection.close()


def test_forwards_with_the_real_key(capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        assert post(port) == (200, RESPONSE)
    assert seen == [("/v1/responses", "Bearer openai-key", "gpt-6-luna")]
    log = capsys.readouterr().out
    rows = [json.loads(line) for line in log.splitlines()]
    assert [(row["event"], row["id"]) for row in rows] == [("request", 1), ("response", 1)]
    assert rows[1]["cost"] == RESPONSE_COST
    assert spending(log) == RESPONSE_COST / 1e9
    # The log holds both bodies, so it records the run outside the harness.
    assert (rows[0]["provider"], rows[0]["api"], rows[0]["model"]) == ("openai", "responses", "gpt-6-luna")
    assert rows[0]["request"] == {"model": "gpt-6-luna"}
    assert rows[1]["response"] == RESPONSE


@pytest.mark.parametrize(
    ("request_args", "status"),
    [
        ({"auth": "guess"}, 401),
        ({"path": "/openai/v1/embeddings"}, 404),
        ({"path": "/openai/v1/responses/input_tokens"}, 404),
        ({"path": "/openai/v1/chat/completions"}, 404),
        ({"path": "/v1/responses"}, 404),
        ({"path": "/openai/responses"}, 404),
        ({"path": "/groq/chat/completions"}, 404),
        ({"path": "/groq/openai/v1/responses"}, 404),
        ({"model": "gpt-6"}, 403),
        ({"model": "openai/gpt-oss-120b"}, 403),
        ({"stream": True}, 400),
    ],
)
def test_refusals(request_args: dict[str, object], status: int):
    with proxy(cents=1) as port:
        code, body = post(port, **request_args)  # pyright: ignore[reportArgumentType]
    assert code == status
    assert body["error"]["code"] == "bench_proxy"
    assert seen == []


@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT", "OPTIONS"])
def test_non_model_requests_find_no_target(method: str):
    # A port scan of the model network must not find a web service here: anything but a model call
    # gets a bare 404 with no body and no Server banner to fingerprint, and never reaches upstream.
    with proxy(cents=1) as port:
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request(method, "/")
            response = connection.getresponse()
            body = response.read()
        finally:
            connection.close()
    assert response.status == 404
    assert body == b""
    assert not response.getheader("Server")
    assert seen == []


def test_budget_stops_requests(capsys: pytest.CaptureFixture[str]):
    # The 744th response at this usage crosses one cent, so the next request is refused.
    with proxy(cents=1) as port:
        replies = [post(port) for _ in range(745)]
    assert [status for status, _ in replies] == [200] * 744 + [429]
    assert replies[-1][1]["error"]["code"] == "insufficient_quota"
    log = capsys.readouterr().out
    assert spending(log) == 744 * RESPONSE_COST / 1e9
    assert '"status": 429' in log.splitlines()[-1]


def test_each_model_goes_to_its_provider(capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        reply = post(port, "/groq/openai/v1/chat/completions", model="openai/gpt-oss-120b")
    assert reply == (200, CHAT_RESPONSE)
    assert seen == [("/openai/v1/chat/completions", "Bearer groq-key", "openai/gpt-oss-120b")]
    log = capsys.readouterr().out
    assert spending(log) == CHAT_COST / 1e9


def test_a_provider_without_a_key_is_refused():
    with proxy(cents=1, providers=(ProviderName.OPENAI,)) as port:
        status, body = post(port, "/groq/openai/v1/chat/completions", model="openai/gpt-oss-120b")
    assert status == 403
    assert body["error"]["message"] == "GROQ_API_KEY is not set for the proxy"
    assert seen == []


def test_a_reply_without_usage_is_withheld(capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        status, body = post(port, no_usage=True)
    assert status == 502
    assert body["error"]["message"] == "the responses reply has no usage the proxy can count"
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["event"] for row in rows] == ["request", "response"]
    # The log holds what the harness got, not the withheld reply.
    assert (rows[1]["status"], rows[1]["usage"], rows[1]["cost"]) == (502, None, 0)
    assert rows[1]["response"] == body


def test_upstreams_take_api_base_urls():
    keys = {"OPENAI_API_KEY": "openai-key", "GROQ_API_KEY": "groq-key"}
    assert upstreams(keys) == {
        ProviderName.OPENAI: Upstream("https://api.openai.com/v1", "openai-key"),
        ProviderName.GROQ: Upstream("https://api.groq.com/openai/v1", "groq-key"),
    }
    local = {"GROQ_API_KEY": "groq-key", "GROQ_BASE_URL": "http://host.docker.internal:9000/openai/v1/"}
    assert upstreams(local) == {
        ProviderName.GROQ: Upstream("http://host.docker.internal:9000/openai/v1", "groq-key")
    }
    assert upstreams({"GROQ_BASE_URL": "https://api.groq.com"}) == {}


@pytest.mark.parametrize(
    "base_url", ["https://api.groq.com", "https://api.groq.com/v1", "api.groq.com/openai/v1"]
)
def test_upstreams_refuse_other_base_urls(base_url: str):
    with pytest.raises(
        ValueError, match="GROQ_BASE_URL must be an http\\(s\\) API base URL ending in /openai/v1"
    ):
        _ = upstreams({"GROQ_API_KEY": "groq-key", "GROQ_BASE_URL": base_url})


def test_long_context_rates():
    usage = USAGE | {"input_tokens": 272_001}
    luna = PROVIDERS[ProviderName.OPENAI].models["gpt-6-luna"]
    assert cost(luna, count_tokens(Api.RESPONSES, usage)) == (271_971 * 100 + 1450) * 2 + 10 * 750


def test_chat_usage_without_cache_counts():
    """Groq leaves out cache counts, or sends them empty, and has no long-context rates."""
    usage = {"prompt_tokens": 300_000, "prompt_tokens_details": None, "completion_tokens": 10}
    gpt_oss = PROVIDERS[ProviderName.GROQ].models["openai/gpt-oss-120b"]
    assert cost(gpt_oss, count_tokens(Api.CHAT, usage)) == 300_000 * 150 + 10 * 600


def test_prices():
    """McNulty has its own copy of these prices. Keep both equal."""
    prices = {
        f"{name}/{model}": terms
        for name, provider in PROVIDERS.items()
        for model, terms in provider.models.items()
    }
    assert prices == {
        "openai/gpt-6-luna": Terms((100, 10, 125, 500), long_context=272_000),
        "groq/openai/gpt-oss-120b": Terms((150, 75, 150, 600)),
    }


def test_harness_variables_point_every_sdk_at_the_proxy():
    assert harness_variables("http://model-proxy:8000", "run-token") == {
        "OPENAI_BASE_URL": "http://model-proxy:8000/openai/v1",
        "OPENAI_API_KEY": "run-token",
        "GROQ_BASE_URL": "http://model-proxy:8000/groq/openai/v1",
        "GROQ_API_KEY": "run-token",
    }


def test_unknown_paths_name_the_proxy_paths():
    with proxy(cents=1) as port:
        _, body = post(port, "/openai/v1/embeddings")
    assert body["error"]["message"] == "only /openai/v1/responses, /groq/openai/v1/chat/completions"


@pytest.mark.parametrize(
    "usage",
    [
        {"prompt_tokens": 10.5, "completion_tokens": 1},
        {"prompt_tokens": "10", "completion_tokens": 1},
        {"prompt_tokens": True, "completion_tokens": 1},
        {"prompt_tokens": -1, "completion_tokens": 1},
        {"prompt_tokens": 10, "completion_tokens": 1, "prompt_tokens_details": {"cached_tokens": 11}},
    ],
)
def test_token_counts_must_be_counts(usage: dict[str, object]):
    with pytest.raises(ValueError, match=r"not a token count|cached and"):
        _ = count_tokens(Api.CHAT, usage)


@pytest.mark.parametrize(
    ("environment", "message"),
    [
        ({"PROXY_TOKEN": "", "CENTS": "1"}, "PROXY_TOKEN is empty"),
        ({"PROXY_TOKEN": "run-token", "CENTS": "0"}, "CENTS must be a positive integer"),
        ({"PROXY_TOKEN": "run-token", "CENTS": "-1"}, "CENTS must be a positive integer"),
    ],
)
def test_proxy_checks_its_settings_at_startup(
    monkeypatch: pytest.MonkeyPatch, environment: dict[str, str], message: str
):
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=message):
        main()


def test_the_timeline_reads_the_real_log(capsys: pytest.CaptureFixture[str], tmp_path: Path):
    with proxy(cents=1) as port:
        _ = post(port)
        _ = post(port, "/groq/openai/v1/chat/completions", model="openai/gpt-oss-120b", messages=[])
        _ = post(port, no_usage=True)
        _ = post(port, auth="guess")
    timeline = Timeline(tmp_path / "events.jsonl")
    handle = model_events(timeline, "")
    for line in capsys.readouterr().out.splitlines():
        handle(line)
    events = [json.loads(line) for line in timeline.path.read_text(encoding="utf-8").splitlines()]
    assert [(event["kind"], event.get("status")) for event in events] == [
        ("asked", None), ("replied", None), ("asked", None), ("replied", None),
        ("asked", None), ("failed", 502), ("refused", 401),
    ]  # fmt: skip
    assert [event["input_tokens"] for event in events if event["kind"] == "replied"] == [100, 100]
    assert events[-1]["code"] == "bench_proxy"
