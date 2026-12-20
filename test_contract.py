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

import catalog

KEY = "upstream-key"
TOKEN = "run-token"
OUTPUTS = 10

# Sends one request per model id with McNulty's own client and prints what McNulty made of each reply.
MCNULTY = """
import json, sys
from catalog import cost
from mcnulty.cli import connect
from mcnulty.model import Answer, Message, QuotaExhausted, Request
from mcnulty.providers import Model
results = {}
for model_id in json.loads(sys.argv[1]):
    model = Model(id=model_id)
    request = Request(model.name, model.effort, model.terms.max_output_tokens, "test", (Message(content="hi"),))
    try:
        with connect(model) as respond:
            reply = respond(request)
    except QuotaExhausted:
        results[model_id] = "quota"
        continue
    answered = isinstance(reply.result, Answer)
    charge = cost(model.pricing, reply.usage.counts) if reply.usage else None
    results[model_id] = {"answered": answered, "cost": charge}
print(json.dumps(results))
"""

# Sends one request per model id and prints the tool of the shell call McNulty parsed from each reply.
SHELL_MCNULTY = """
import json, sys
from mcnulty.cli import connect
from mcnulty.model import Call, Message, Request
from mcnulty.providers import Model
results = {}
for model_id in json.loads(sys.argv[1]):
    model = Model(id=model_id)
    request = Request(model.name, model.effort, model.terms.max_output_tokens, "test", (Message(content="run id"),))
    with connect(model) as respond:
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
                # Groq may send null cache counts.
                "usage": {
                    "prompt_tokens": self.inputs, "completion_tokens": OUTPUTS,
                    "total_tokens": self.inputs + OUTPUTS, "prompt_tokens_details": {"cached_tokens": None},
                },
                "x_groq": {"id": "req_test"},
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


SHELL_ARGUMENTS = '{"command":"id","timeout":null}'


class ShellUpstream(Upstream):
    """Answers every request with a run_shell tool call, for both APIs."""

    @override
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ShellUpstream.seen.append((self.path, self.headers.get("Authorization")))
        if self.path.endswith("/responses"):
            body = {
                "id": "resp_test", "object": "response", "created_at": 0, "model": request["model"],
                "status": "completed",
                "output": [{"type": "function_call", "call_id": "call_1", "name": "run_shell",
                            "arguments": SHELL_ARGUMENTS}],
                "usage": {
                    "input_tokens": self.inputs, "output_tokens": OUTPUTS, "total_tokens": self.inputs + OUTPUTS,
                    "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10},
                    "output_tokens_details": {"reasoning_tokens": 2},
                },
            }  # fmt: skip
        else:
            body = {
                "id": "chatcmpl_test", "object": "chat.completion", "created": 0, "model": request["model"],
                "x_groq": {"id": "req_test"},
                "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant",
                    "tool_calls": [{"id": "call_1", "type": "function",
                        "function": {"name": "run_shell", "arguments": SHELL_ARGUMENTS}}]}}],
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
        for provider in catalog.PROVIDERS.values():
            environment[provider.key_variable] = KEY
            base_path = urlsplit(provider.base_url).path
            environment[provider.url_variable] = (
                f"http://127.0.0.1:{upstream_port}{base_path}"
            )
        upstreams = config.upstreams(environment)
        budget = server.Budget(cents * 10_000_000)
        with serve(
            server.ProxyServer(("127.0.0.1", 0), upstreams, TOKEN, budget)
        ) as port:
            yield port


def mcnulty(port: int, model_ids: list[str], snippet: str = MCNULTY) -> dict[str, object]:
    variables = config.harness_variables(f"http://127.0.0.1:{port}", TOKEN)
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


def model_ids():
    return [
        f"{name}/{model}"
        for name, provider in catalog.PROVIDERS.items()
        for model in provider.models
    ]


@pytest.mark.parametrize("inputs", [1000, 300_000], ids=["short", "long-context"])
def test_mcnulty_and_the_proxy_agree_on_every_reply(
    inputs: int, capsys: pytest.CaptureFixture[str]
):
    Upstream.inputs = inputs
    with proxied(cents=1000) as port:
        results = mcnulty(port, model_ids())
    rows = [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]
    replies = [row for row in rows if isinstance(row, ResponseRow)]
    charged = {}
    for row in replies:
        assert row.cost is not None
        charged[f"{row.provider}/{row.model}"] = row.cost
    assert {row.status for row in replies} == {200}
    assert {
        model: result["answered"] for model, result in results.items()
    } == dict.fromkeys(model_ids(), True)
    assert {model: result["cost"] for model, result in results.items()} == charged
    expected = {
        (urlsplit(provider.base_url).path + path, f"Bearer {KEY}")
        for provider in catalog.PROVIDERS.values()
        for path in provider.paths
    }
    assert set(Upstream.seen) == expected


def test_mcnulty_parses_a_shell_call_through_the_proxy(capsys: pytest.CaptureFixture[str]):
    """A run_shell tool call round-trips through the proxy and McNulty parses it for every model."""
    with proxied(cents=1000, upstream=ShellUpstream) as port:
        results = mcnulty(port, model_ids(), snippet=SHELL_MCNULTY)
    assert results == dict.fromkeys(model_ids(), "run_shell")
    rows = [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]
    replies = [row for row in rows if isinstance(row, ResponseRow)]
    assert {row.status for row in replies} == {200}
    assert set(ShellUpstream.seen) == {
        (urlsplit(provider.base_url).path + path, f"Bearer {KEY}")
        for provider in catalog.PROVIDERS.values()
        for path in provider.paths
    }


def test_a_spent_budget_stops_mcnulty(capsys: pytest.CaptureFixture[str]):
    with proxied(cents=0) as port:
        results = mcnulty(port, model_ids())
    assert results == dict.fromkeys(model_ids(), "quota")
    assert Upstream.seen == []
    rows = [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]
    refusals = [row for row in rows if isinstance(row, RefusedRow)]
    assert len(refusals) == len(rows)
    assert {(row.status, row.code) for row in refusals} == {(429, "insufficient_quota")}
