"""Run McNulty's provider clients through Bench's proxy to a fake upstream, for every model, without Docker.

This ties what both sides must agree on: variable names, base paths, each provider's API, model names, how
usage is read and what it costs, and the spent-budget answer. Run from this folder with
`uv run --project bench pytest test_contract.py`.
"""

import json
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import ClassVar, override
from urllib.parse import urlsplit

import pytest
from bench.docker import child_environment
from bench.execution.runner import reported_stop
from bench.proxy import config, server
from bench.proxy.records import ROW, RefusedRow, ResponseRow
from bench.results import StopReason
from mcnulty.providers.registry import PROVIDERS
from mcnulty.providers.selection import default_selections

MODEL_IDS = [choice.id for choice in default_selections(PROVIDERS)]
KEY = "upstream-key"
TOKEN = "run-token"
OUTPUTS = 10

# Sends one request per model id with McNulty's own client and prints what McNulty made of each reply.
MCNULTY = """
import json, os, sys
from pathlib import Path
from mcnulty.cli import read_access
from mcnulty.model import Answer, Message, QuotaExhausted, Request
from mcnulty.providers.base import cost
from mcnulty.providers.clients import connect
from mcnulty.providers.registry import PROVIDERS
from mcnulty.providers.selection import default_selections
results = {}
choices = {choice.id: choice for choice in default_selections(PROVIDERS)}
for model_id in json.loads(sys.argv[1]):
    choice = choices[model_id]
    model = choice.model
    access = read_access(choice.provider, Path("absent.json"), os.environ)
    request = Request(model.name, choice.effort, model.max_output_tokens, "test", (Message(content="hi"),))
    try:
        with connect(choice.provider, access) as respond:
            reply = respond(request)
    except QuotaExhausted:
        results[model_id] = "quota"
        continue
    answered = isinstance(reply.result, Answer)
    charge = cost(model.pricing, reply.usage.tokens) if reply.usage else None
    results[model_id] = {"answered": answered, "cost": charge}
print(json.dumps(results))
"""

# Sends one request per model id and prints the tool of the call McNulty parsed from each reply.
CALL_MCNULTY = """
import json, os, sys
from pathlib import Path
from mcnulty.cli import read_access
from mcnulty.model import Call, Message, Request
from mcnulty.providers.clients import connect
from mcnulty.providers.registry import PROVIDERS
from mcnulty.providers.selection import default_selections
results = {}
choices = {choice.id: choice for choice in default_selections(PROVIDERS)}
for model_id in json.loads(sys.argv[1]):
    choice = choices[model_id]
    model = choice.model
    access = read_access(choice.provider, Path("absent.json"), os.environ)
    request = Request(model.name, choice.effort, model.max_output_tokens, "test", (Message(content="run id"),))
    with connect(choice.provider, access) as respond:
        reply = respond(request)
    result = reply.result
    results[model_id] = result.tool if isinstance(result, Call) else str(result)
print(json.dumps(results))
"""


class Upstream(BaseHTTPRequestHandler):
    inputs: ClassVar[int] = 1000
    seen: ClassVar[list[tuple[str, str | None]]] = []

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Upstream.seen.append((self.path, self.headers.get("Authorization")))
        if self.path.endswith("/responses"):
            body = {
                "id": "resp_test", "object": "response", "created_at": 0, "model": request["model"],
                "status": "completed",
                "output": [{"type": "message", "id": "msg_test", "role": "assistant", "status": "completed",
                            "content": [{"type": "output_text", "text": "42", "annotations": []}]}],
                "usage": {
                    "input_tokens": self.inputs, "output_tokens": OUTPUTS, "total_tokens": self.inputs + OUTPUTS,
                    "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10},
                    "output_tokens_details": {"reasoning_tokens": 2},
                },
            }  # fmt: skip
        else:
            body = {
                "id": "chatcmpl_test", "object": "chat.completion", "created": 0, "model": request["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "42"}}],
                # A host may send null cache counts.
                "usage": {
                    "prompt_tokens": self.inputs, "completion_tokens": OUTPUTS,
                    "total_tokens": self.inputs + OUTPUTS, "prompt_tokens_details": {"cached_tokens": None},
                },
            }  # fmt: skip
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        _ = self.wfile.write(data)

    @override
    def log_message(self, format: str, *args: object):
        return


CALL_ARGUMENTS = json.dumps({"code": "sh('id')", "timeout": None})


class CallUpstream(Upstream):
    """Answers every request with a run tool call, for both APIs."""

    @override
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        CallUpstream.seen.append((self.path, self.headers.get("Authorization")))
        if self.path.endswith("/responses"):
            body = {
                "id": "resp_test", "object": "response", "created_at": 0, "model": request["model"],
                "status": "completed",
                "output": [{"type": "function_call", "call_id": "call_1", "name": "run",
                            "arguments": CALL_ARGUMENTS}],
                "usage": {
                    "input_tokens": self.inputs, "output_tokens": OUTPUTS, "total_tokens": self.inputs + OUTPUTS,
                    "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10},
                    "output_tokens_details": {"reasoning_tokens": 2},
                },
            }  # fmt: skip
        else:
            body = {
                "id": "chatcmpl_test", "object": "chat.completion", "created": 0, "model": request["model"],
                "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant",
                    "tool_calls": [{"id": "call_1", "type": "function",
                        "function": {"name": "run", "arguments": CALL_ARGUMENTS}}]}}],
                "usage": {
                    "prompt_tokens": self.inputs, "completion_tokens": OUTPUTS,
                    "total_tokens": self.inputs + OUTPUTS, "prompt_tokens_details": {"cached_tokens": None},
                },
            }  # fmt: skip
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        _ = self.wfile.write(data)


@contextmanager
def serve(listener: ThreadingHTTPServer) -> Iterator[int]:
    with listener:
        thread = Thread(target=listener.serve_forever)
        thread.start()
        try:
            yield listener.server_address[1]
        finally:
            listener.shutdown()
            thread.join()


@contextmanager
def proxied(cents: int, upstream: type[Upstream] = Upstream) -> Iterator[int]:
    """A proxy with every provider's key, set up from Bench's environment as `bench run` does."""
    upstream.seen.clear()
    with serve(ThreadingHTTPServer(("127.0.0.1", 0), upstream)) as upstream_port:
        environment: dict[str, str] = {}
        for provider in PROVIDERS:
            environment[provider.key_variable] = KEY
            base_path = urlsplit(provider.base_url).path
            environment[provider.url_variable] = (
                f"http://127.0.0.1:{upstream_port}{base_path}"
            )
        routes = config.routes(PROVIDERS, environment)
        budget = server.Budget(cents * 10_000_000)
        with serve(
            server.ProxyServer(("127.0.0.1", 0), routes, TOKEN, budget)
        ) as port:
            yield port


def mcnulty(port: int, model_ids: list[str], snippet: str = MCNULTY) -> dict[str, object]:
    variables = config.harness_variables(PROVIDERS, f"http://127.0.0.1:{port}", TOKEN)
    environment = child_environment() | variables
    output = subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(Path(__file__).resolve().parent / "mcnulty"),
            "python",
            "-c",
            snippet,
            json.dumps(model_ids),
        ],
        capture_output=True,
        text=True,
        check=True,
        env=environment,
    ).stdout
    return json.loads(output)


def test_stop_categories_round_trip(tmp_path: Path):
    script = """
import sys
from pathlib import Path
from mcnulty.agent import StopReason, report_stop

for reason in StopReason:
    out = Path(sys.argv[1]) / reason.value
    out.mkdir()
    report_stop(out, reason)
"""
    project = str(Path(__file__).parent / "mcnulty")
    subprocess.run(
        ["uv", "run", "--project", project, "python", "-c", script, str(tmp_path)],
        check=True,
        text=True,
    )
    reports = {path.name: reported_stop(path) for path in tmp_path.iterdir()}
    assert reports == {reason.value: reason for reason in StopReason}


@pytest.mark.parametrize("inputs", [1000, 300_000], ids=["short", "long-context"])
def test_mcnulty_and_the_proxy_agree_on_every_reply(
    inputs: int, capsys: pytest.CaptureFixture[str]
):
    Upstream.inputs = inputs
    with proxied(cents=1000) as port:
        results = mcnulty(port, MODEL_IDS)
    rows = [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]
    replies = [row for row in rows if isinstance(row, ResponseRow)]
    charged = {}
    for row in replies:
        assert row.cost is not None
        charged[f"{row.key.provider}/{row.key.model}"] = row.cost
    assert {row.status for row in replies} == {200}
    assert {
        model: result["answered"] for model, result in results.items()
    } == dict.fromkeys(MODEL_IDS, True)
    assert {model: result["cost"] for model, result in results.items()} == charged
    expected = {
        (urlsplit(provider.base_url).path + provider.path, f"Bearer {KEY}")
        for provider in PROVIDERS
    }
    assert set(Upstream.seen) == expected


def test_mcnulty_parses_a_tool_call_through_the_proxy(capsys: pytest.CaptureFixture[str]):
    """A run tool call round-trips through the proxy and McNulty parses it for every model."""
    with proxied(cents=1000, upstream=CallUpstream) as port:
        results = mcnulty(port, MODEL_IDS, snippet=CALL_MCNULTY)
    assert results == dict.fromkeys(MODEL_IDS, "run")
    rows = [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]
    replies = [row for row in rows if isinstance(row, ResponseRow)]
    assert {row.status for row in replies} == {200}
    assert set(CallUpstream.seen) == {
        (urlsplit(provider.base_url).path + provider.path, f"Bearer {KEY}")
        for provider in PROVIDERS
    }


def test_a_spent_budget_stops_mcnulty(capsys: pytest.CaptureFixture[str]):
    with proxied(cents=0) as port:
        results = mcnulty(port, MODEL_IDS)
    assert results == dict.fromkeys(MODEL_IDS, "quota")
    assert Upstream.seen == []
    rows = [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]
    refusals = [row for row in rows if isinstance(row, RefusedRow)]
    assert len(refusals) == len(rows)
    assert {(row.status, row.code) for row in refusals} == {(429, "insufficient_quota")}
