import json
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from bench.proxy import Budget, cost, handler
from bench.results import spending

USAGE = {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10},
         "output_tokens": 10}  # fmt: skip
RESPONSE_COST = 13_450
seen: list[tuple[str, str | None]] = []


class Upstream(BaseHTTPRequestHandler):
    def do_POST(self):
        _ = self.rfile.read(int(self.headers["Content-Length"]))
        seen.append((self.path, self.headers.get("Authorization")))
        body = {"input_tokens": 100} if self.path.endswith("/input_tokens") else {"usage": USAGE}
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
def proxy(cents: int) -> Iterator[int]:
    seen.clear()
    with serve(Upstream) as upstream:
        budget = Budget(cents * 10_000_000)
        with serve(handler("real-key", "run-token", f"http://127.0.0.1:{upstream}/v1", budget)) as port:
            yield port


def post(port: int, path: str = "/v1/responses", auth: str = "run-token", **body: object):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        data = json.dumps({"model": "gpt-6-luna", **body}).encode()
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
        assert post(port, "/v1/responses/input_tokens") == (200, {"input_tokens": 100})
        assert post(port) == (200, {"usage": USAGE})
    assert seen == [("/v1/responses/input_tokens", "Bearer real-key"), ("/v1/responses", "Bearer real-key")]
    log = capsys.readouterr().out
    rows = [json.loads(line) for line in log.splitlines()]
    assert [(row["event"], row["id"]) for row in rows] == [
        ("request", 1), ("response", 1), ("request", 2), ("response", 2),
    ]  # fmt: skip
    assert [row["cost"] for row in rows if row["event"] == "response"] == [0, RESPONSE_COST]
    assert spending(log) == RESPONSE_COST / 1e9
    # The log holds both bodies, so it records the run outside the harness.
    assert rows[2]["request"] == {"model": "gpt-6-luna"}
    assert rows[3]["response"] == {"usage": USAGE}


@pytest.mark.parametrize(
    ("request_args", "status"),
    [
        ({"auth": "guess"}, 401),
        ({"path": "/v1/chat/completions"}, 404),
        ({"model": "gpt-6"}, 403),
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


def test_long_context_rates():
    usage = USAGE | {"input_tokens": 272_001}
    assert cost("gpt-6-luna", usage) == (271_971 * 100 + 1450) * 2 + 10 * 750


def test_groq_rates_without_cache_counts():
    usage = {"input_tokens": 300_000, "output_tokens": 10}
    assert cost("openai/gpt-oss-120b", usage) == 300_000 * 150 + 10 * 600
