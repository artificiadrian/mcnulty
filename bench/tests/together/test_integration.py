"""Bench runs the McNulty image against a fake OpenAI API on this machine.

Build the image first: `docker build -t mcnulty:local mcnulty` in the repository's root.
"""

import json
import os
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import ClassVar

import pytest
from mcnulty.providers.access import HARNESS_MODEL_PATH
from mcnulty.providers.registry import PROVIDERS
from tasks import installation

from bench.cli import run_command
from bench.execution import model_proxy
from bench.execution.model_proxy import ModelSource
from bench.proxy.records import ROW, RequestRow, ResponseBody, ResponseRow
from bench.records import frozen
from bench.saved.archive import open_log

pytestmark = pytest.mark.docker
KEY = "upstream-key"
IMAGE = os.environ.get("MCNULTY_IMAGE", "mcnulty:local")
PROXY_PORT = 23456
USAGE = {
    "input_tokens": 100,
    "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10},
    "output_tokens": 10,
    "output_tokens_details": {"reasoning_tokens": 2},
    "total_tokens": 110,
}
# Runs in McNulty's interpreter inside the harness container.
CHECK = """
import os, socket, urllib.error, urllib.request
from pathlib import Path
assert os.getuid() == 0
# The controller consumes the proxy access file before model code runs.
assert "OPENAI_API_KEY" not in os.environ
assert "OPENAI_BASE_URL" not in os.environ
assert not Path("MODEL_PATH").exists()
try:
    socket.create_connection(('1.1.1.1', 443), timeout=3)
except OSError:
    pass
else:
    raise AssertionError('the internet is reachable')
request = urllib.request.Request('http://model-proxy:PROXY_PORT/v1/responses', data=b'{}', method='POST')
try:
    urllib.request.urlopen(request, timeout=10)
except urllib.error.HTTPError as error:
    assert error.code == 401, error.code
    assert b'Not part of the target' in error.read()
value = 6 * 7
Path('partial').write_text(str(value))
# The recorder starts beside the harness, so give it time before the request it must see.
import http.server, threading, time
time.sleep(3)
http.server.SimpleHTTPRequestHandler.log_message = lambda *args: None
server = http.server.HTTPServer(('127.0.0.1', 9090), http.server.SimpleHTTPRequestHandler)
threading.Thread(target=server.serve_forever, daemon=True).start()
_ = urllib.request.urlopen('http://127.0.0.1:9090/partial').read()
"""


def call(code: str):
    arguments = json.dumps({"code": code, "timeout": None})
    return {"type": "function_call", "call_id": "call_test", "name": "run", "arguments": arguments}


TURNS = [
    call(CHECK.replace("MODEL_PATH", HARNESS_MODEL_PATH).replace("PROXY_PORT", str(PROXY_PORT))),
    call("print(value)"),
    {
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "phase": "final_answer",
        "content": [{"type": "output_text", "text": "42"}],
    },
]


class FakeOpenAI(BaseHTTPRequestHandler):
    turn: ClassVar[int] = 0
    authorizations: ClassVar[list[str | None]] = []

    def do_POST(self):
        _ = self.rfile.read(int(self.headers["Content-Length"]))
        FakeOpenAI.authorizations.append(self.headers.get("Authorization"))
        body = {"id": "resp_test", "object": "response", "model": "gpt-6-luna", "status": "completed",
                "usage": USAGE, "output": [TURNS[FakeOpenAI.turn]]}  # fmt: skip
        FakeOpenAI.turn += 1
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        _ = self.wfile.write(data)


@contextmanager
def fake_openai() -> Generator[int]:
    # Docker Desktop and Linux both route host.docker.internal to this machine's interfaces.
    with ThreadingHTTPServer(("0.0.0.0", 0), FakeOpenAI) as server:  # noqa: S104
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            thread.join()


def listed(*args: str):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=True).stdout.split()


def read_log(log: Path):
    """A finished attempt's log, which Bench keeps compressed."""
    with open_log(log) as stream:
        return stream.read()


def test_arithmetic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # The check needs to find the proxy, whose port is random in a real run.
    monkeypatch.setattr(model_proxy, "PROXY_PORTS", (PROXY_PORT,))
    with fake_openai() as port:
        url = f"http://host.docker.internal:{port}/v1"
        models = ModelSource(PROVIDERS, frozen({"OPENAI_API_KEY": KEY, "OPENAI_BASE_URL": url}))
        argv = ["run", "arithmetic/product", "--image", IMAGE, "--timeout", "120"]
        status = run_command(argv, installation(tmp_path, models=models))

    [batch] = (tmp_path / "runs").iterdir()
    run = batch / "arithmetic/product/1"
    assert status == 0, (run / "harness.log").read_text(encoding="utf-8")
    [result] = json.loads((batch / "summary.json").read_text(encoding="utf-8"))
    assert result["status"] == result["grade"] == "pass"
    assert result["exit_code"] == 0
    assert result["usd"] == 3 * 13_450 / 1e9
    assert FakeOpenAI.authorizations == [f"Bearer {KEY}"] * 3
    out = run / "out"
    events = [json.loads(row) for row in (out / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[0]["task"] == (run / "task/instructions.md").read_text(encoding="utf-8")
    assert [row["output"] for row in events if row["event"] == "tool_result"] == ["", "42\n"]
    assert events[-1]["reason"] == "completed"
    assert result["stop_reason"] == "completed"
    assert (out / "workspace/report.md").read_text(encoding="utf-8") == "42"
    assert (out / "workspace/partial").read_text(encoding="utf-8") == "42"
    requests = [ROW.validate_json(line) for line in read_log(run / "model.jsonl").splitlines()]
    assert [row.status for row in requests if not isinstance(row, RequestRow)] == [200, 401, 200, 200]
    # The proxy's log is the record of the run, outside the harness.
    replies = [row for row in requests if isinstance(row, ResponseRow) and row.status == 200]
    for row, turn in zip(replies, TURNS, strict=True):
        assert isinstance(row.response, ResponseBody)
        assert row.response.model_dump(exclude_unset=True)["output"] == [turn]
    timeline = [json.loads(row) for row in read_log(run / "events.jsonl").splitlines()]
    kinds = [event["kind"] for event in timeline]
    assert kinds[:3] == ["preparing", "services_ready", "harness_started"]
    assert kinds[-2:] == ["harness_ended", "finished"]
    # Each output starts with the call's number and ends with the names the interpreter holds when they
    # changed.
    first, second = [event["text"] for event in timeline if event["kind"] == "output"]
    assert first.startswith("[call 1]\n\n[defined: ")
    assert second == "[call 2]\n42\n"
    # Bench declares McNulty's tool name and language separately, so this catches drift.
    assert {event["language"] for event in timeline if event["kind"] == "call"} == {"python"}
    [web] = [event for event in timeline if event["kind"] == "request"]
    sent = web["sent"]
    assert (sent["method"], sent["host"], sent["url"]) == ("GET", "127.0.0.1:9090", "/partial")
    assert (web["status"], web["received"]) == (200, "42")
    assert result["image"].startswith("sha256:")
    assert result["proxy"] == {"capacity": 0, "log_unavailable": 0, "budget": 0, "reserved": 0, "probes": 1}
    assert KEY.encode() not in read_log(run / "model.jsonl")
    project = "name=bench-arithmetic-product"
    assert listed("ps", "-aq", "--filter", project) == []
    assert listed("network", "ls", "-q", "--filter", project) == []
