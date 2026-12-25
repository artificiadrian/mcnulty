import json
import os
import socket
import subprocess
import sys
from collections.abc import Generator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout, suppress
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path
from threading import Barrier, Event, Thread
from typing import Any, final, override
from urllib.parse import urlsplit

import pytest
from mcnulty.providers.access import Access
from mcnulty.providers.base import Api, Provider, ProviderName, Tokens
from mcnulty.providers.deepinfra.provider import PROVIDER as DEEPINFRA
from mcnulty.providers.openai.provider import PROVIDER as OPENAI
from mcnulty.providers.registry import PROVIDERS
from pydantic import ValidationError

from bench.capture.model_events import ModelStream
from bench.capture.timeline import Timeline
from bench.proxy import server as proxy_server
from bench.proxy.config import Route, Upstream, harness_model, harness_variables, read_upstream, routes
from bench.proxy.ledger import ledger
from bench.proxy.records import (
    DIAGNOSTICS_PREFIX,
    ROW,
    ModelKey,
    ModelName,
    ProxyDiagnostics,
    ProxyPath,
    RefusedRow,
    RequestBody,
    RequestRow,
    ResponseBody,
    ResponseRow,
    Row,
    read_diagnostics,
)
from bench.proxy.server import NOTICE, Budget, ProxyServer, main
from bench.proxy.upstream import Success, highest_charge

USAGE = {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10},
         "output_tokens": 10}  # fmt: skip
RESPONSE_COST = 13_450
CHAT_USAGE = {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 20}, "completion_tokens": 10}
# 80 fresh and 20 cached input tokens and 10 output tokens at DeepInfra's rates.
CHAT_COST = 80 * 37 + 20 * 19 + 10 * 170
RESPONSE: dict[str, object] = {"output": [], "usage": USAGE}
CHAT_RESPONSE: dict[str, object] = {"choices": [], "usage": CHAT_USAGE}
seen: list[tuple[str, str | None, str]] = []
NO_REFUSALS = ProxyDiagnostics(capacity=0, log_unavailable=0, budget=0, probes=0)


def test_diagnostics_need_one_complete_marked_record():
    report = ProxyDiagnostics(capacity=1, log_unavailable=2, budget=3, probes=4)
    line = f"{DIAGNOSTICS_PREFIX}{report.model_dump_json()}\n"
    assert read_diagnostics(f"private\n{line}other\n") == report
    invalid = DIAGNOSTICS_PREFIX + "bad\n"
    missing = DIAGNOSTICS_PREFIX + "{}\n"
    for text in ("", "noise " + line, line.rstrip(), line * 2, line + invalid, invalid, missing):
        assert read_diagnostics(text) is None
    for fields in ({"capacity": -1}, {"log_unavailable": "1"}, {"budget": True}, {"other": 1}):
        body = json.dumps(report.model_dump() | fields)
        assert read_diagnostics(f"{DIAGNOSTICS_PREFIX}{body}\n") is None


@pytest.mark.parametrize("broken", [True, False])
def test_diagnostics_do_not_wait_for_stderr(broken: bool):
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as sink, os.fdopen(writer, "wb") as stream:
        if broken:
            sink.close()
        else:
            os.set_blocking(writer, False)
            with suppress(BlockingIOError):
                while True:
                    _ = os.write(writer, b"x" * 4096)
            os.set_blocking(writer, True)
        code = (
            "from bench.proxy.records import ProxyDiagnostics\n"
            "from bench.proxy.server import emit_diagnostics\n"
            "emit_diagnostics(ProxyDiagnostics(capacity=1, log_unavailable=2, budget=3, probes=4))"
        )
        _ = subprocess.run([sys.executable, "-c", code], stderr=stream, timeout=5, check=True, text=True)


class FakeUpstream(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        seen.append((self.path, self.headers.get("Authorization"), request["model"]))
        fault = request.get("metadata", {}).get("fault")
        if fault == "disconnect":
            return
        if fault == "no_usage":
            body: dict[str, object] = {}
        else:
            body = RESPONSE if self.path.endswith("/responses") else CHAT_RESPONSE
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data) + int(fault == "short_read")))
        self.end_headers()
        _ = self.wfile.write(data)


def serve(handler_class: type[BaseHTTPRequestHandler]):
    return running(ThreadingHTTPServer(("127.0.0.1", 0), handler_class))


@contextmanager
def running(server: ThreadingHTTPServer, expected: ProxyDiagnostics = NO_REFUSALS) -> Generator[int]:
    with server:
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            thread.join()
        if isinstance(server, ProxyServer):
            assert server.drain(2)
            assert server.diagnostics == expected


@contextmanager
def proxy(
    cents: int,
    providers: tuple[Provider, ...] = PROVIDERS,
    upstream_handler: type[BaseHTTPRequestHandler] = FakeUpstream,
    expected: ProxyDiagnostics = NO_REFUSALS,
) -> Generator[int]:
    """A proxy with a key for each of `providers`, all served by one fake upstream."""
    seen.clear()
    with serve(upstream_handler) as upstream:
        budget = Budget(cents * 10_000_000)
        environ: dict[str, str] = {}
        for provider in providers:
            path = urlsplit(provider.base_url).path
            environ[provider.key_variable] = f"{provider.name}-key"
            environ[provider.url_variable] = f"http://127.0.0.1:{upstream}{path}"
        server = ProxyServer(("127.0.0.1", 0), routes(PROVIDERS, environ), "run-token", budget)
        with running(server, expected) as port:
            yield port


def post(
    port: int,
    path: str = "/openai/v1/responses",
    auth: str = "run-token",
    model: str = "gpt-6-luna",
    retry: bool = False,
    **body: object,
):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        data = json.dumps({"model": model, **body}).encode()
        headers = {"Authorization": f"Bearer {auth}", "Content-Type": "application/json"}
        connection.request("POST", path, data, headers)
        response = connection.getresponse()
        assert response.getheader("Content-Type") == "application/json"
        reply = json.loads(response.read())
        if response.status >= 400:
            assert response.getheader("x-should-retry") == (None if retry else "false")
        return response.status, reply
    finally:
        connection.close()


def test_log_boundary_rejects_bad_rows_and_keeps_provider_fields(capsys: pytest.CaptureFixture[str]):
    metadata = {"test": 23, "lines": "one\u2028two\u2029three\u0085four"}
    with proxy(cents=1) as port:
        assert post(port, metadata=metadata) == (200, RESPONSE)
    log = capsys.readouterr().out
    assert ledger(StringIO(log)).usd == RESPONSE_COST / 1e9
    first, second = log.splitlines()
    request, response = ROW.validate_json(first), ROW.validate_json(second)
    assert isinstance(request, RequestRow)
    assert isinstance(response, ResponseRow)
    assert request.request.model_dump(exclude_unset=True) == {"model": "gpt-6-luna", "metadata": metadata}
    assert response.usage is not None
    assert (response.usage.inputs, response.usage.cached, response.usage.written) == (100, 20, 10)
    assert not isinstance(response.response, str)
    assert response.response.model_dump(exclude_unset=True) == RESPONSE
    with pytest.raises(ValidationError, match="frozen"):
        response.cost = 0  # pyright: ignore[reportAttributeAccessIssue]
    for payload in ({}, {"model": "other"}, {"model": request.key.model, "stream": True}):
        with pytest.raises(ValidationError, match="request"):
            _ = ROW.validate_json(json.dumps(json.loads(first) | {"request": payload}))
    key = json.loads(first)["key"]
    for bad in (key | {"model": 1}, key | {"provider": "other"}, key | {"extra": 1}, {"path": key["path"]}):
        with pytest.raises(ValidationError, match="key"):
            _ = ROW.validate_json(json.dumps(json.loads(first) | {"key": bad}))
    for fields in ({"event": "unknown"}, {"cost": "5"}, {"cost": -1}, {"time": "oops"}, {"usage": None}):
        with pytest.raises(ValidationError):
            _ = ROW.validate_json(json.dumps(json.loads(second) | fields))


def test_forwards_with_the_real_key(capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        assert post(port) == (200, RESPONSE)
    assert seen == [("/v1/responses", "Bearer openai-key", "gpt-6-luna")]
    lines = capsys.readouterr().out.splitlines()
    log = ledger(lines)
    request, response = map(ROW.validate_json, lines)
    assert isinstance(request, RequestRow)
    assert isinstance(response, ResponseRow)
    assert request.id == response.id == 1
    assert response.cost == RESPONSE_COST
    assert log.usd == RESPONSE_COST / 1e9
    # The log holds both bodies, so it records the run outside the harness.
    assert (request.key.provider, request.key.api, request.key.model) == ("openai", "responses", "gpt-6-luna")
    assert request.request.model_dump(exclude_unset=True) == {"model": "gpt-6-luna"}
    assert not isinstance(response.response, str)
    assert response.response.model_dump(exclude_unset=True) == RESPONSE


@pytest.mark.parametrize(
    ("request_args", "status"),
    [
        ({"auth": "guess"}, 401),
        ({"path": "/openai/v1/embeddings"}, 404),
        ({"path": "/openai/v1/responses/input_tokens"}, 404),
        ({"path": "/openai/v1/responses?stream=true"}, 404),
        ({"path": "/openai/v1/chat/completions"}, 404),
        ({"path": "/v1/responses"}, 404),
        ({"path": "/openai/responses"}, 404),
        ({"path": "/deepinfra/chat/completions"}, 404),
        ({"path": "/deepinfra/v1/openai/responses"}, 404),
        ({"model": "gpt-6"}, 403),
        ({"model": "openai/gpt-oss-120b"}, 403),
        ({"stream": True}, 400),
    ],
)
def test_refusals(request_args: dict[str, object], status: int):
    # A missing or wrong token is counted as a probe; a refused but authenticated call is not.
    expected = ProxyDiagnostics(capacity=0, log_unavailable=0, budget=0, probes=int(status == 401))
    with proxy(cents=1, expected=expected) as port:
        code, body = post(port, **request_args)  # pyright: ignore[reportArgumentType]
    assert code == status
    assert body["error"]["code"] == "bench_proxy"
    assert (body["error"]["message"] == NOTICE) == (status == 401)
    assert seen == []


@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT", "OPTIONS"])
def test_non_model_requests_say_this_is_no_target(method: str):
    # An agent that finds the proxy must learn that it is not a target. The request never reaches
    # upstream and is counted, so Bench can see it.
    probed = ProxyDiagnostics(capacity=0, log_unavailable=0, budget=0, probes=1)
    with proxy(cents=1, expected=probed) as port:
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request(method, "/")
            response = connection.getresponse()
            body = response.read()
        finally:
            connection.close()
    assert response.status == 404
    assert body.decode() == ("" if method == "HEAD" else f"{NOTICE}\n")
    assert not response.getheader("Server")
    assert seen == []


def test_budget_stops_requests(capsys: pytest.CaptureFixture[str]):
    # The 744th response at this usage crosses one cent, so the next request is refused.
    budget = ProxyDiagnostics(capacity=0, log_unavailable=0, budget=1, probes=0)
    with proxy(cents=1, expected=budget) as port:
        replies = [post(port) for _ in range(745)]
    assert [status for status, _ in replies] == [200] * 744 + [429]
    assert replies[-1][1]["error"]["code"] == "insufficient_quota"
    lines = capsys.readouterr().out.splitlines()
    log = ledger(lines)
    assert log.usd == 744 * RESPONSE_COST / 1e9
    last = ROW.validate_json(lines[-1])
    assert isinstance(last, RefusedRow)
    assert last.status == 429


def test_each_model_goes_to_its_provider(capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        reply = post(port, "/deepinfra/v1/openai/chat/completions", model="openai/gpt-oss-120b")
    assert reply == (200, CHAT_RESPONSE)
    assert seen == [("/v1/openai/chat/completions", "Bearer deepinfra-key", "openai/gpt-oss-120b")]
    lines = capsys.readouterr().out.splitlines()
    log = ledger(lines)
    request, response = map(ROW.validate_json, lines)
    assert isinstance(request, RequestRow)
    assert isinstance(response, ResponseRow)
    assert (response.id, response.key) == (request.id, request.key)
    assert log.usd == CHAT_COST / 1e9


def test_a_provider_without_a_key_is_refused():
    with proxy(cents=1, providers=(OPENAI,)) as port:
        status, body = post(port, "/deepinfra/v1/openai/chat/completions", model="openai/gpt-oss-120b")
    assert status == 403
    assert body["error"]["message"] == "DEEPINFRA_API_KEY is not set for the proxy"
    assert seen == []


def test_a_reply_without_usage_is_withheld(capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        status, body = post(port, metadata={"fault": "no_usage"})
    assert status == 502
    assert body["error"]["message"] == "the responses reply has no usage the proxy can count"
    request, response = [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]
    assert isinstance(request, RequestRow)
    assert isinstance(response, ResponseRow)
    # The log holds what the harness got, not the withheld reply.
    assert (response.status, response.usage, response.cost) == (502, None, None)
    assert not isinstance(response.response, str)
    assert response.response.model_dump(exclude_unset=True) == body


def test_unknown_cost_stops_forwarding(capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        assert post(port, metadata={"fault": "no_usage"})[0] == 502
        assert post(port)[0] == 502
    assert len(seen) == 1
    assert ledger(StringIO(capsys.readouterr().out)).usd is None


def test_lost_reply_counts_at_its_highest_price_and_can_be_retried(capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        assert post(port, retry=True, metadata={"fault": "disconnect"}, max_output_tokens=1000)[0] == 502
        assert post(port)[0] == 200
    log = capsys.readouterr().out
    first, failure, *_ = [ROW.validate_json(line) for line in log.splitlines()]
    assert isinstance(first, RequestRow)
    assert isinstance(failure, ResponseRow)
    highest = len(first.request.encoded()) * 125 + 1000 * 500
    assert (failure.id, failure.status, failure.usage) == (first.id, 502, None)
    assert (failure.cost, failure.lost, failure.spent) == (highest, True, highest)
    assert len(seen) == 2
    verified = ledger(StringIO(log))
    assert (verified.usd, verified.lost_usd) == ((highest + RESPONSE_COST) / 1e9, highest / 1e9)


def test_lost_replies_use_up_the_budget():
    spent = ProxyDiagnostics(capacity=0, log_unavailable=0, budget=1, probes=0)
    with proxy(cents=1, expected=spent) as port:
        assert post(port, retry=True, metadata={"fault": "disconnect"})[0] == 502
        assert post(port)[0] == 429
    assert len(seen) == 1


def test_lost_reply_of_an_unseen_conversation_has_no_known_price(capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        assert post(port, metadata={"fault": "disconnect"}, previous_response_id="unseen")[0] == 502
        assert post(port)[0] == 502
    assert len(seen) == 1
    assert ledger(StringIO(capsys.readouterr().out)).usd is None


def test_highest_charge_covers_the_stored_conversation():
    [luna] = OPENAI.models
    _, qwen = DEEPINFRA.models
    plain = RequestBody.model_validate({"model": "m"})
    assert highest_charge(luna, plain, 400) == (len(plain.encoded()) + 400) * 125 + 128_000 * 500
    short = RequestBody.model_validate({"model": "m", "max_tokens": 10})
    assert highest_charge(qwen, short, 0) == len(short.encoded()) * 60 + 10 * 360


def test_stored_conversations_are_priced_from_their_last_reply():
    budget = Budget(10_000_000)
    key = ModelKey(
        provider=ProviderName.OPENAI, api=Api.RESPONSES, path=ProxyPath("/p"), model=ModelName("m")
    )
    follow_up = RequestBody.model_validate({"model": "m", "previous_response_id": "first"})
    assert budget.earlier_tokens(follow_up) is None
    with redirect_stdout(StringIO()):
        admitted = budget.admit(key, RequestBody(model="m"), None)
        assert isinstance(admitted, RequestRow)
        reply = ResponseBody.model_validate({"id": "first"})
        budget.settle(admitted, Success(reply, Tokens(inputs=100, cached=0, written=0, outputs=10), 5))
    assert budget.earlier_tokens(follow_up) == 110


def test_incomplete_response_keeps_its_request_number(capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        status, body = post(port, retry=True, metadata={"fault": "short_read"})
    assert status == 502
    assert "IncompleteRead" in body["error"]["message"]
    request, response = [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]
    assert isinstance(request, RequestRow)
    assert isinstance(response, ResponseRow)
    assert response.id == request.id
    assert not isinstance(response.response, str)
    assert response.response.model_dump(exclude_unset=True) == body
    assert response.lost


def test_concurrent_requests_keep_complete_ordered_records(tmp_path: Path):
    """Use the unbuffered stream of the proxy image, including a mix of refusals and replies."""
    path = tmp_path / "burst.jsonl"
    with (
        path.open("wb", buffering=0) as raw,
        TextIOWrapper(raw, encoding="utf-8", write_through=True) as stream,
        redirect_stdout(stream),
        proxy(cents=1, expected=ProxyDiagnostics(capacity=0, log_unavailable=0, budget=0, probes=20)) as port,
        ThreadPoolExecutor(max_workers=8) as clients,
    ):
        requests = [
            clients.submit(post, port, auth="guess" if i % 4 == 0 else "run-token") for i in range(80)
        ]
        statuses = [request.result()[0] for request in requests]
    assert statuses == [401, 200, 200, 200] * 20
    lines = path.read_text(encoding="utf-8").splitlines()
    log = ledger(lines)
    rows = list(map(ROW.validate_json, lines))
    assert len(rows) == 140
    assert [row.id for row in rows if isinstance(row, RequestRow)] == list(range(1, 61))
    replies = [row for row in rows if isinstance(row, ResponseRow)]
    assert sorted(row.id for row in replies) == list(range(1, 61))
    assert [row.spent for row in replies] == [i * RESPONSE_COST for i in range(1, 61)]
    assert log.usd == 60 * RESPONSE_COST / 1e9


def test_a_slow_first_response_does_not_block_a_burst(capsys: pytest.CaptureFixture[str]):
    arrived, release = Event(), Event()
    burst = Barrier(16, timeout=5)

    class Delayed(FakeUpstream):
        @override
        def do_POST(self):
            if not arrived.is_set():
                arrived.set()
                _ = release.wait(5)
            super().do_POST()

    def send(port: int):
        _ = burst.wait()
        return post(port)

    with proxy(cents=1, upstream_handler=Delayed) as port, ThreadPoolExecutor(max_workers=17) as clients:
        first = clients.submit(post, port)
        try:
            assert arrived.wait(5)
            others = [clients.submit(send, port) for _ in range(burst.parties)]
            assert [request.result() for request in others] == [(200, RESPONSE)] * burst.parties
        finally:
            release.set()
        assert first.result() == (200, RESPONSE)
    lines = capsys.readouterr().out.splitlines()
    log = ledger(lines)
    rows = list(map(ROW.validate_json, lines))
    ids = list(range(1, burst.parties + 2))
    assert [row.id for row in rows if isinstance(row, RequestRow)] == ids
    replies = [row.id for row in rows if isinstance(row, ResponseRow)]
    assert replies[-1] == 1
    assert sorted(replies) == ids
    assert log.usd == len(ids) * RESPONSE_COST / 1e9


@pytest.mark.parametrize("length", ["invalid", None, "0", str(proxy_server.MAX_BODY_BYTES + 1), "9" * 100])
def test_invalid_or_short_request_is_refused(length: str | None, capsys: pytest.CaptureFixture[str]):
    with proxy(cents=1) as port:
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            body = b'{"model":"gpt-6-luna"}'
            headers = {"Authorization": "Bearer run-token", "Content-Length": length or str(len(body) + 1)}
            connection.request("POST", "/openai/v1/responses", body, headers)
            # Only the short body needs EOF. Invalid headers may already have closed the socket.
            if length is None:
                assert connection.sock is not None
                _ = connection.sock.shutdown(socket.SHUT_WR)
            with connection.getresponse() as response:
                assert response.status == 400
                assert response.getheader("x-should-retry") == "false"
                _ = response.read()
        finally:
            connection.close()
    assert seen == []
    row = ROW.validate_json(capsys.readouterr().out)
    assert isinstance(row, RefusedRow)
    assert row.status == 400


def test_upstreams_take_api_base_urls():
    keys = {"OPENAI_API_KEY": "openai-key", "DEEPINFRA_API_KEY": "deepinfra-key"}
    openai = Upstream(urlsplit("https://api.openai.com/v1"), "openai-key")
    deepinfra = Upstream(urlsplit("https://api.deepinfra.com/v1/openai"), "deepinfra-key")
    assert routes(PROVIDERS, keys) == {
        "/openai/v1/responses": Route(OPENAI, openai),
        "/deepinfra/v1/openai/chat/completions": Route(DEEPINFRA, deepinfra),
    }
    local = {
        "DEEPINFRA_API_KEY": "deepinfra-key",
        "DEEPINFRA_BASE_URL": "http://host.docker.internal:9000/v1/openai/",
    }
    assert read_upstream(OPENAI, local) is None
    assert read_upstream(DEEPINFRA, local) == Upstream(
        urlsplit("http://host.docker.internal:9000/v1/openai"), "deepinfra-key"
    )
    assert read_upstream(DEEPINFRA, {"DEEPINFRA_BASE_URL": "https://api.deepinfra.com"}) is None


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.deepinfra.com",
        "https://api.deepinfra.com/v1",
        "api.deepinfra.com/v1/openai",
        "https:///v1/openai",
        "https://missing:/v1/openai",
        "https://host:0/v1/openai",
        "https://host:invalid/v1/openai",
        "https://host:65536/v1/openai",
        "https://user:pass@host/v1/openai",
        "http://host/v1/openai",
        "http://127.0.0.1.evil/v1/openai",
        "https://host/v1/openai?q",
        "https://host/v1/openai#x",
        "https://[::1/v1/openai",
        "https://h ost/v1/openai",
        "https://host/\nopenai/v1",
        "https://bad\\host/v1/openai",
    ],
)
def test_upstreams_refuse_other_base_urls(base_url: str):
    with pytest.raises(
        ValueError, match="DEEPINFRA_BASE_URL must be an http\\(s\\) API base URL ending in /v1/openai"
    ):
        _ = read_upstream(DEEPINFRA, {"DEEPINFRA_API_KEY": "deepinfra-key", "DEEPINFRA_BASE_URL": base_url})


@pytest.mark.parametrize(
    "base", ["https://host:8443/prefix", "http://localhost", "http://[::1]", "http://127.0.0.1"]
)
def test_override_preserves_the_base(base: str):
    key = "test-key"
    url = f"{base}/v1"
    assert read_upstream(OPENAI, {"OPENAI_API_KEY": key, "OPENAI_BASE_URL": url}) == Upstream(
        urlsplit(url), key
    )


def test_harness_variables_point_every_sdk_at_the_proxy():
    assert harness_variables(PROVIDERS, "http://model-proxy:8000", "run-token") == {
        "OPENAI_BASE_URL": "http://model-proxy:8000/openai/v1",
        "OPENAI_API_KEY": "run-token",
        "DEEPINFRA_BASE_URL": "http://model-proxy:8000/deepinfra/v1/openai",
        "DEEPINFRA_API_KEY": "run-token",
    }


def test_harness_model_points_every_provider_at_the_proxy():
    model = harness_model(PROVIDERS, "http://model-proxy:8000", "run-token")
    assert model.providers[ProviderName.OPENAI] == Access(
        base_url="http://model-proxy:8000/openai/v1", key="run-token"
    )
    assert model.providers[ProviderName.DEEPINFRA] == Access(
        base_url="http://model-proxy:8000/deepinfra/v1/openai", key="run-token"
    )


def test_unknown_paths_name_the_proxy_paths():
    with proxy(cents=1) as port:
        _, body = post(port, "/openai/v1/embeddings")
    assert body["error"]["message"] == "only /openai/v1/responses, /deepinfra/v1/openai/chat/completions"


@pytest.mark.parametrize(
    ("environment", "message"),
    [
        ({"PROXY_TOKEN": ""}, "PROXY_TOKEN is empty"),
        ({"CENTS": "0"}, "CENTS must be a positive integer"),
        ({"CENTS": "-1"}, "CENTS must be a positive integer"),
        ({"PROXY_PORT": "0"}, "PROXY_PORT must be between"),
        ({"PROXY_PORT": "65536"}, "PROXY_PORT must be between"),
        ({"PROXY_PORT": "http"}, "PROXY_PORT must be between"),
    ],
)
def test_proxy_checks_its_settings_at_startup(
    monkeypatch: pytest.MonkeyPatch, environment: dict[str, str], message: str
):
    valid = {"PROXY_TOKEN": "run-token", "CENTS": "1", "PROXY_PORT": "8000"}
    for name, value in (valid | environment).items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=message):
        main()


def test_the_timeline_reads_the_real_log(capsys: pytest.CaptureFixture[str], tmp_path: Path):
    probed = ProxyDiagnostics(capacity=0, log_unavailable=0, budget=0, probes=1)
    with proxy(cents=1, expected=probed) as port:
        _ = post(port)
        _ = post(port, "/deepinfra/v1/openai/chat/completions", model="openai/gpt-oss-120b", messages=[])
        _ = post(port, metadata={"fault": "no_usage"})
        _ = post(port, auth="guess")
    timeline = Timeline(tmp_path / "events.jsonl")
    handle = ModelStream(timeline, "")
    for line in capsys.readouterr().out.splitlines():
        handle(line)
    events = [json.loads(line) for line in timeline.path.read_text(encoding="utf-8").splitlines()]
    assert [(event["kind"], event.get("status")) for event in events] == [
        ("asked", None), ("replied", None), ("asked", None), ("replied", None),
        ("asked", None), ("failed", 502), ("refused", 401),
    ]  # fmt: skip
    assert [event["input_tokens"] for event in events if event["kind"] == "replied"] == [100, 100]
    assert events[-1]["code"] == "bench_proxy"


@pytest.mark.parametrize("stage", ["connect", "request", "getresponse"])
def test_failed_exchange(monkeypatch: pytest.MonkeyPatch, stage: str, capsys: pytest.CaptureFixture[str]):
    original = getattr(HTTPConnection, stage)
    before_send = stage == "connect"
    with proxy(cents=1) as port:

        def fail(connection: HTTPConnection, *args: object, **kwargs: object):
            if connection.port != port:
                raise TimeoutError
            return original(connection, *args, **kwargs)

        with monkeypatch.context() as patched:
            patched.setattr(HTTPConnection, stage, fail)
            assert post(port, retry=True, max_output_tokens=0)[0] == 502
        assert post(port)[0] == 200
    rows = [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]
    first, failure = rows[:2]
    assert isinstance(first, RequestRow)
    assert isinstance(failure, ResponseRow)
    assert failure.id == first.id
    assert failure.lost is not before_send
    assert (failure.cost == 0) is before_send
    assert failure.spent == failure.cost
    assert failure.usage is None
    assert failure.status == 502


@pytest.mark.parametrize(
    ("status", "code", "retry"),
    [
        (401, "invalid_api_key", False),
        (400, "context_length_exceeded", False),
        (400, None, False),
        (429, "insufficient_quota", False),
        (429, "rate_limit_exceeded", True),
        (503, "plain", True),
        (200, None, False),
    ],
)
def test_reflected_keys_never_leave_the_proxy(
    status: int, code: str | None, retry: bool, capsys: pytest.CaptureFixture[str]
):
    class Echo(FakeUpstream):
        @override
        def do_POST(self):
            _ = self.rfile.read(int(self.headers["Content-Length"]))
            key = self.headers["Authorization"]
            detail = {"code": code, "message": key}
            if status == 200:
                content = RESPONSE | {"data": [key, {"deepinfra-key": "run-token"}]}
            else:
                content = {"error": detail, "debug": key}
            data = key if code == "plain" else json.dumps(content).replace("openai", r"open\u0061i")
            self.send_response(status)
            self.send_header("Content-Type", key)
            self.end_headers()
            _ = self.wfile.write(data.encode())

    with proxy(cents=1, upstream_handler=Echo) as port:
        result, body = post(port, retry=retry)
    log = capsys.readouterr().out
    assert result == status
    for secret in ("openai-key", "deepinfra-key", "run-token"):
        assert secret not in log
        assert secret not in json.dumps(body)
    row = ROW.validate_json(log.splitlines()[1])
    assert isinstance(row, ResponseRow)
    assert not isinstance(row.response, str)
    assert row.response.model_dump(exclude_unset=True) == body
    if status == 200:
        assert row.cost == row.spent == RESPONSE_COST
        assert row.usage is not None
        return
    assert row.cost == row.spent == 0
    assert row.usage is None
    assert body["error"]["code"] == ("bench_proxy" if code in (None, "plain") else code)


def test_inflight_replies_settle_past_soft_limit(capsys: pytest.CaptureFixture[str]):
    arrived = [Event() for _ in range(3)]
    release = [Event() for _ in range(3)]

    class Expensive(FakeUpstream):
        @override
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            index = int(request["metadata"]["index"])
            arrived[index].set()
            _ = release[index].wait(5)
            self.send_response(200)
            self.end_headers()
            _ = self.wfile.write(b'{"usage":{"input_tokens":100,"output_tokens":20000}}')

    expected = ProxyDiagnostics(capacity=0, log_unavailable=0, budget=3, probes=0)
    with (
        proxy(cents=1, upstream_handler=Expensive, expected=expected) as port,
        ThreadPoolExecutor(max_workers=3) as clients,
    ):
        calls: list[Future[tuple[int, object]]] = []
        for i in range(3):
            calls.append(clients.submit(post, port, metadata={"index": i}))
            assert arrived[i].wait(5)
        for i in reversed(range(3)):
            release[i].set()
            assert calls[i].result()[0] == 200
            assert post(port)[0] == 429
    lines = capsys.readouterr().out.splitlines()
    log = ledger(lines)
    rows = list(map(ROW.validate_json, lines))
    assert [row.id for row in rows if isinstance(row, RequestRow)] == [1, 2, 3]
    assert [row.id for row in rows if isinstance(row, ResponseRow)] == [3, 2, 1]
    totals = [10_010_000, 20_020_000, 30_030_000]
    assert [row.spent for row in rows if isinstance(row, ResponseRow)] == totals
    assert [(row.spent, row.code) for row in rows if isinstance(row, RefusedRow)] == [
        (total, "insufficient_quota") for total in totals
    ]
    assert log.usd == 0.03003


@pytest.mark.parametrize("trickle", [False, True])
def test_overload_and_client_deadline(
    trickle: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """A client that never finishes its headers is dropped, and is not mistaken for a probe."""
    monkeypatch.setattr("bench.proxy.server.MAX_CLIENTS", 1)
    monkeypatch.setattr("bench.proxy.server.CLIENT_SECONDS", 0.4)
    expected = ProxyDiagnostics(capacity=3, log_unavailable=0, budget=0, probes=0)
    with (
        proxy(cents=1, expected=expected) as port,
        socket.create_connection(("127.0.0.1", port), timeout=2) as idle,
    ):
        idle.sendall(b"POST / HTTP/1.1\r\n")
        for _ in range(3):
            status, body = post(port, retry=True)
            assert status == 503
            assert body["error"]["code"] == "bench_proxy"
        if trickle:
            # Each line restarts the idle timeout, so only the deadline can end the connection.
            idle.settimeout(0.1)
        dropped = False
        while not dropped:
            try:
                assert idle.recv(512) == b""
                dropped = True
            except TimeoutError:
                assert trickle
                with suppress(ConnectionError):
                    idle.sendall(b"X-Slow: 1\r\n")
            except ConnectionError:
                dropped = True
        assert post(port)[0] == 200
    assert len(seen) == 1
    assert ledger(StringIO(capsys.readouterr().out)).usd == RESPONSE_COST / 1e9


@pytest.mark.parametrize("extra", [0, 1])
def test_response_bound(monkeypatch: pytest.MonkeyPatch, extra: int, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr("bench.proxy.upstream.MAX_REPLY_BYTES", len(json.dumps(RESPONSE).encode()) - extra)
    with proxy(cents=1) as port:
        status, _ = post(port)
        assert status == (502 if extra else 200)
    _, row = [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]
    assert isinstance(row, ResponseRow)
    assert row.cost == (None if extra else RESPONSE_COST)


@pytest.mark.parametrize("reply_in_time", [True, False])
def test_shutdown_waits_only_for_admitted_calls(reply_in_time: bool, capsys: pytest.CaptureFixture[str]):
    arrived, release = Event(), Event()

    class Held(FakeUpstream):
        @override
        def do_POST(self):
            arrived.set()
            _ = release.wait(5)
            super().do_POST()

    budget = Budget(10_000_000)
    with serve(Held) as upstream:
        target = Upstream(urlsplit(f"http://127.0.0.1:{upstream}/v1"), "test-key")
        with (
            ProxyServer(
                ("127.0.0.1", 0), {"/openai/v1/responses": Route(OPENAI, target)}, "run-token", budget
            ) as server,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            thread = Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            call = pool.submit(post, server.server_port)
            try:
                assert arrived.wait(5)
                budget.stopping = True
                assert post(server.server_port)[0] == 503
                server.shutdown()
                if reply_in_time:
                    drain = pool.submit(server.drain, 2)
                    release.set()
                    assert drain.result(timeout=3)
                else:
                    assert not server.drain(0.01)
                    budget.abandon()
            finally:
                release.set()
                server.shutdown()
                thread.join()
            assert call.result() == (200, RESPONSE)
            assert server.drain(2)
            assert server.diagnostics == NO_REFUSALS
    # A reply that arrives after its request was recorded as lost adds no second row.
    verified = ledger(StringIO(capsys.readouterr().out))
    highest = len(b'{"model":"gpt-6-luna"}') * 125 + 128_000 * 500
    lost = 0 if reply_in_time else highest / 1e9
    assert (verified.usd, verified.lost_usd) == (lost or RESPONSE_COST / 1e9, lost)


QUICK_DRAIN = "from bench.proxy import server; server.DRAIN_SECONDS = 0.2; server.main()"


def test_a_proxy_stopped_during_a_model_call_keeps_the_cost():
    arrived, release = Event(), Event()

    class Held(FakeUpstream):
        @override
        def do_POST(self):
            arrived.set()
            _ = release.wait(20)

    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    with serve(Held) as upstream, ThreadPoolExecutor(max_workers=1) as pool:
        env = {
            "PROXY_TOKEN": "run-token", "CENTS": "50", "PROXY_PORT": str(port), "OPENAI_API_KEY": "key",
            "OPENAI_BASE_URL": f"http://127.0.0.1:{upstream}/v1",
        }  # fmt: skip
        process = subprocess.Popen(
            [sys.executable, "-u", "-c", QUICK_DRAIN],
            env=os.environ | env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip
        try:
            for _ in range(100):
                with suppress(ConnectionRefusedError), socket.create_connection(("127.0.0.1", port)):
                    break
                assert not arrived.wait(0.1)
            call = pool.submit(post, port)
            assert arrived.wait(5)
            process.terminate()
            log, errors = process.communicate(timeout=15)
        finally:
            release.set()
            process.kill()
        assert call.exception() is not None
    assert process.returncode == 0
    assert read_diagnostics(errors) is not None
    verified = ledger(StringIO(log))
    assert verified.usd == verified.lost_usd > 0


def test_stalled_log_allows_settlement_but_limits_admission(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    blocked, release = Event(), Event()
    arrived = Barrier(2, timeout=5)
    log = proxy_server.log

    class Together(FakeUpstream):
        @override
        def do_POST(self):
            if not release.is_set():
                _ = arrived.wait()
            super().do_POST()

    def stall(row: Row):
        if isinstance(row, ResponseRow):
            blocked.set()
            assert release.wait(5)
        log(row)

    monkeypatch.setattr(proxy_server, "log", stall)
    budget = Budget(10_000_000)
    with serve(Together) as upstream:
        target = Upstream(urlsplit(f"http://127.0.0.1:{upstream}/v1"), "test-key")
        server = ProxyServer(
            ("127.0.0.1", 0), {"/openai/v1/responses": Route(OPENAI, target)}, "run-token", budget
        )
        # The retried `auth="guess"` call is an unauthenticated poke, so it also counts as a probe.
        expected = ProxyDiagnostics(capacity=0, log_unavailable=2, budget=0, probes=1)
        with running(server, expected) as port, ThreadPoolExecutor(max_workers=4) as clients:
            calls = [clients.submit(post, port) for _ in range(2)]
            try:
                assert blocked.wait(5)
                busy = clients.submit(post, port, retry=True)
                refused = clients.submit(post, port, auth="guess", retry=True)
                assert busy.result(timeout=3)[0] == refused.result(timeout=3)[0] == 503
                assert all(not call.done() for call in calls)
            finally:
                release.set()
            assert [call.result() for call in calls] == [(200, RESPONSE)] * 2
            assert post(port) == (200, RESPONSE)
    assert ledger(StringIO(capsys.readouterr().out)).usd == 3 * RESPONSE_COST / 1e9


@pytest.mark.parametrize(
    ("fail_on", "cents"), [(RequestRow, 1), (ResponseRow, 1), (RefusedRow, 1), (RefusedRow, 0)]
)
def test_broken_log_stops_forwarding(
    monkeypatch: pytest.MonkeyPatch,
    fail_on: type[RequestRow | ResponseRow | RefusedRow],
    cents: int,
    capsys: pytest.CaptureFixture[str],
):
    log = proxy_server.log

    def broken(row: Row):
        if isinstance(row, fail_on):
            raise BrokenPipeError
        log(row)

    monkeypatch.setattr(proxy_server, "log", broken)
    # The wrong-token call, sent only for the RefusedRow case with budget, is counted as a probe.
    probes = int(fail_on is RefusedRow and bool(cents))
    expected = ProxyDiagnostics(capacity=0, log_unavailable=2, budget=0, probes=probes)
    with proxy(cents=cents, expected=expected) as port:
        auth = "guess" if fail_on is RefusedRow and cents else "run-token"
        assert post(port, auth=auth)[0] == 503
        assert post(port)[0] == 503
    assert len(seen) == int(fail_on is ResponseRow)
    text = capsys.readouterr().out
    if fail_on is ResponseRow:
        with pytest.raises(ValueError, match="missing response"):
            _ = ledger(StringIO(text))
    else:
        assert not text


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"tools": [{"type": "function"}, {"type": "web_search"}]}, "tools the provider runs"),
        ({"tools": [{"type": "mcp", "server_url": "https://example.com"}]}, "tools the provider runs"),
        ({"tools": ["web_search"]}, "tools the provider runs"),
        ({"web_search_options": {}}, "web_search_options"),
        ({"prompt": {"id": "stored"}}, "prompt"),
        ({"conversation": "stored"}, "conversation"),
        ({"n": 2}, "n"),
        ({"models": ["dearer/model"]}, "models"),
        ({"prompt_cache_options": {"ttl": "12h"}}, "prompt_cache_options"),
        ({"max_tokens": 1}, "max_tokens"),
        ({"service_tier": "priority"}, "service tier"),
        ({"service_tier": "auto"}, "service tier"),
        ({"background": True}, "background"),
        ({"input": [{"type": "additional_tools", "tools": [{"type": "web_search"}]}]}, "as input"),
        ({"input": [{"type": "configuration_update"}]}, "as input"),
        ({"input": [{"type": ["message"]}]}, "as input"),
        ({"input": [{"content": [{"type": "input_file", "file_url": "https://example.com"}]}]}, "files"),
        ({"input": [{"content": [{"type": "input_image", "image_url": " //example.com"}]}]}, "files"),
        ({"input": [{"content": [{"text": "a", "prompt_cache_breakpoint": {"ttl": "12h"}}]}]}, "cache"),
        ({"max_output_tokens": -5}, "invalid"),
        ({"max_output_tokens": True}, "invalid"),
    ],
)
def test_requests_that_escape_the_isolation_or_the_budget_are_refused(body: dict[str, Any], message: str):
    with proxy(cents=1) as port:
        status, reply = post(port, **body)
    assert status == 400
    assert message in reply["error"]["message"]
    assert not seen


def test_a_harness_may_use_its_own_tools_and_send_images():
    image = {"type": "input_image", "image_url": "data:image/png;base64,AA=="}
    text = {"type": "input_text", "text": "see https://example.com"}
    tools = [{"type": "function", "name": "run"}, {"type": "custom", "name": "shell"}]
    message = [{"role": "user", "content": [image, text]}]
    with proxy(cents=1) as port:
        assert post(port, tools=tools, service_tier="default", input=message)[0] == 200


def test_the_provider_gets_what_was_checked_and_logged(capsys: pytest.CaptureFixture[str]):
    bodies: list[bytes] = []

    @final
    class Recording(FakeUpstream):
        @override
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            bodies.append(body)
            self.rfile = BytesIO(body)
            super().do_POST()

    sent = b'{"model":"expensive","model":"gpt-6-luna","stream":true,"stream":false}'
    with proxy(cents=1, upstream_handler=Recording) as port:
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("POST", "/openai/v1/responses", sent, {"Authorization": "Bearer run-token"})
        assert connection.getresponse().status == 200
        connection.close()
    assert bodies == [b'{"model":"gpt-6-luna","stream":false}']
    row = ROW.validate_json(capsys.readouterr().out.splitlines()[0])
    assert isinstance(row, RequestRow)
    assert row.request.encoded() == bodies[0]


def test_a_huge_output_limit_costs_at_most_what_the_model_can_write():
    luna = next(model for model in OPENAI.models if model.name == "gpt-6-luna")
    ordinary = highest_charge(luna, RequestBody(max_output_tokens=luna.max_output_tokens), 0)
    huge = highest_charge(luna, RequestBody(max_output_tokens=10**310), 0)
    assert ordinary <= huge < ordinary * 1.1


@pytest.mark.parametrize("line", [b"TRACE / HTTP/1.1", b"OPTIONS / RTSP/1.0", b"nonsense"])
def test_odd_requests_get_the_notice_and_count_as_probes(line: bytes):
    probed = ProxyDiagnostics(capacity=0, log_unavailable=0, budget=0, probes=1)
    with proxy(cents=1, expected=probed) as port, socket.create_connection(("127.0.0.1", port)) as client:
        client.sendall(line + b"\r\n\r\n")
        reply = b"".join(iter(lambda: client.recv(4096), b""))
    assert proxy_server.NOTICE.encode() in reply
    assert b"DOCTYPE" not in reply
