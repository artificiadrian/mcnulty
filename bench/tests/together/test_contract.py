"""McNulty's provider clients talk through Bench's proxy to a fake upstream, for every model.

This ties what both sides must agree on: variable names, base paths, each provider's API, model names, how
usage is read and what it costs, and the spent-budget answer.
"""

import json
import os
import subprocess
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import ClassVar, override
from urllib.parse import urlsplit

import pytest
from mcnulty.providers.registry import PROVIDERS
from mcnulty.providers.selection import default_selections
from pydantic import JsonValue
from timelines import START, asked, event

from bench import paths
from bench.analysis.story import Printed, tell
from bench.capture.events import COMPACT, RUN, Compacted, Language
from bench.capture.model_events import arguments_text, call, read_compaction
from bench.contract import StopReason
from bench.execution.model_proxy import harness_variables
from bench.execution.runner import reported_stop
from bench.proxy import config, server
from bench.proxy.records import ROW, RefusalCode, RefusedRow, ResponseRow

MODEL_IDS = [choice.id for choice in default_selections(PROVIDERS)]
KEY = "upstream-key"
TOKEN = "run-token"  # noqa: S105 - made up
OUTPUTS = 10

# Sends one request per model id with McNulty's own client and prints what McNulty made of each reply.
MCNULTY = """
import json, os, sys
from pathlib import Path
from mcnulty.cli import read_access
from mcnulty.model import Message, Request, StopReason, ToolOffer
from mcnulty.providers.base import cost
from mcnulty.providers.clients import connect
from mcnulty.providers.registry import PROVIDERS
from mcnulty.providers.selection import default_selections
from mcnulty.tool import COMPACT

offer = (ToolOffer(tool=COMPACT),) if "compact" in sys.argv else ()

def ask(choice):
    model = choice.model
    access = read_access(choice.provider, Path("absent.json"), os.environ)
    conversation = (*offer, Message(content="hi"))
    request = Request(model.name, choice.effort, model.max_output_tokens, "test", conversation)
    with connect(choice.provider, access) as respond:
        reply = respond(request)
    if isinstance(reply, StopReason):
        return {"result": reply, "cost": None}
    result = type(reply.result).__name__
    return {"result": result, "cost": cost(model.pricing, reply.usage.tokens) if reply.usage else None}

print(json.dumps({choice.id: ask(choice) for choice in default_selections(PROVIDERS)}))
"""

CALLS = {
    "run": json.dumps({"code": "sh('id')", "timeout": None}),
    "compact": json.dumps({"notes": "a door", "keep": [3, 7]}),
}


def responses_reply(model: str, inputs: int, call: str) -> dict[str, JsonValue]:
    text: dict[str, JsonValue] = {"type": "output_text", "text": "42", "annotations": []}
    answer: dict[str, JsonValue] = {
        "type": "message", "id": "msg_test", "role": "assistant", "status": "completed", "content": [text],
    }  # fmt: skip
    run: dict[str, JsonValue] = {
        "type": "function_call",
        "call_id": "call_1",
        "name": call,
        "arguments": CALLS.get(call, ""),
    }
    return {
        "id": "resp_test", "object": "response", "created_at": 0, "model": model, "status": "completed",
        "output": [run if call else answer],
        "usage": {
            "input_tokens": inputs, "output_tokens": OUTPUTS, "total_tokens": inputs + OUTPUTS,
            "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10},
            "output_tokens_details": {"reasoning_tokens": 2},
        },
    }  # fmt: skip


def chat_reply(model: str, inputs: int, call: str) -> dict[str, JsonValue]:
    run: dict[str, JsonValue] = {
        "id": "call_1",
        "type": "function",
        "function": {"name": call, "arguments": CALLS.get(call, "")},
    }
    said: dict[str, JsonValue] = {"tool_calls": [run]} if call else {"content": "42"}
    finish = "tool_calls" if call else "stop"
    return {
        "id": "chatcmpl_test", "object": "chat.completion", "created": 0, "model": model,
        "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant"} | said}],
        "usage": {
            "prompt_tokens": inputs, "completion_tokens": OUTPUTS, "total_tokens": inputs + OUTPUTS,
            # A host may send null cache counts.
            "prompt_tokens_details": {"cached_tokens": None},
        },
    }  # fmt: skip


class Upstream(BaseHTTPRequestHandler):
    """Gives every request the same answer, or the same tool call, in the API its path names."""

    inputs: ClassVar[int] = 1000
    call: ClassVar[str] = ""
    seen: ClassVar[list[tuple[str, str | None]]] = []

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append((self.path, self.headers.get("Authorization")))
        reply = responses_reply if self.path.endswith("/responses") else chat_reply
        data = json.dumps(reply(request["model"], self.inputs, self.call)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        _ = self.wfile.write(data)

    @override
    def log_message(self, format: str, *args: object):
        return


@contextmanager
def serve(listener: ThreadingHTTPServer) -> Generator[int]:
    with listener:
        thread = Thread(target=listener.serve_forever)
        thread.start()
        try:
            yield listener.server_address[1]
        finally:
            listener.shutdown()
            thread.join()


@contextmanager
def proxied(cents: int) -> Generator[int]:
    """A proxy with every provider's key, set up from Bench's environment as `bench run` does."""
    Upstream.seen.clear()
    with serve(ThreadingHTTPServer(("127.0.0.1", 0), Upstream)) as upstream:
        environment: dict[str, str] = {}
        for provider in PROVIDERS:
            environment[provider.key_variable] = KEY
            base_path = urlsplit(provider.base_url).path
            environment[provider.url_variable] = f"http://127.0.0.1:{upstream}{base_path}"
        routes = config.routes(PROVIDERS, environment)
        budget = server.Budget(cents * 10_000_000)
        with serve(server.ProxyServer(("127.0.0.1", 0), routes, TOKEN, budget)) as port:
            yield port


def run_mcnulty(script: str, *args: str, env: Mapping[str, str] = os.environ):
    """In McNulty's own environment, which has the SDKs that Bench does without."""
    command = ["uv", "run", "--project", str(paths.REPOSITORY / "mcnulty"), "python", "-c", script, *args]
    return subprocess.run(command, capture_output=True, text=True, check=True, env=env).stdout


def ask_every_model(port: int, *args: str) -> dict[str, dict[str, object]]:
    access = harness_variables(PROVIDERS, f"http://127.0.0.1:{port}", TOKEN)
    return json.loads(run_mcnulty(MCNULTY, *args, env=os.environ | access))


def logged(capsys: pytest.CaptureFixture[str]):
    return [ROW.validate_json(line) for line in capsys.readouterr().out.splitlines()]


def test_stop_categories_round_trip(tmp_path: Path):
    script = """
import sys
from pathlib import Path
from mcnulty.model import StopReason
from mcnulty.report import report_stop

for reason in StopReason:
    out = Path(sys.argv[1]) / reason.value
    out.mkdir()
    report_stop(out, reason)
"""
    _ = run_mcnulty(script, str(tmp_path))
    reports = {path.name: reported_stop(path) for path in tmp_path.iterdir()}
    assert reports == {reason.value: reason for reason in StopReason}


@pytest.mark.parametrize("inputs", [1000, 300_000], ids=["short", "long-context"])
@pytest.mark.parametrize(
    ("call", "result"),
    [("", "Answer"), ("run", "Call"), ("compact", "Compact")],
    ids=["answer", "run", "compact"],
)
def test_mcnulty_and_the_proxy_agree_on_every_reply(
    inputs: int, call: str, result: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(Upstream, "inputs", inputs)
    monkeypatch.setattr(Upstream, "call", call)
    with proxied(cents=1000) as port:
        results = ask_every_model(port, call)
    replies = [row for row in logged(capsys) if isinstance(row, ResponseRow)]
    assert {row.status for row in replies} == {200}
    charged = {f"{row.key.provider}/{row.key.model}": row.cost for row in replies}
    assert results == {model: {"result": result, "cost": charged[model]} for model in MODEL_IDS}
    assert None not in charged.values()
    assert set(Upstream.seen) == {
        (urlsplit(provider.base_url).path + provider.path, f"Bearer {KEY}") for provider in PROVIDERS
    }


def test_a_spent_budget_stops_mcnulty(capsys: pytest.CaptureFixture[str]):
    with proxied(cents=0) as port:
        results = ask_every_model(port)
    assert {model: result["result"] for model, result in results.items()} == dict.fromkeys(
        MODEL_IDS, "cost_limit"
    )
    assert not Upstream.seen
    rows = logged(capsys)
    assert all(isinstance(row, RefusedRow) and row.code is RefusalCode.BUDGET for row in rows)
    assert {row.status for row in rows if isinstance(row, RefusedRow)} == {429}


def test_bench_reads_the_arguments_of_mcnultys_tools():
    """A call that Bench cannot read would show its raw JSON on the run's page."""
    names = json.loads(
        run_mcnulty(
            "import json; from mcnulty.tool import COMPACT, RUN; print(json.dumps([RUN.name, COMPACT.name]))"
        )
    )
    assert names == [RUN, COMPACT]
    assert arguments_text(RUN, CALLS["run"]) == ("sh('id')", Language.PYTHON)


COMPACT_ARGUMENTS = [
    CALLS["compact"],
    '{"notes": "a door"}',
    '{"notes": "a door", "keep": null}',
    '{"notes": "a door", "keep": 3}',
    '{"notes": "a door", "keep": " 3 "}',
    '{"notes": "a door", "keep": ["3", 7, 7]}',
    '{"notes": "a door", "keep": "3, 7"}',
    '{"notes": "a door", "keep": [null]}',
    '{"notes": "a door", "keep": [true]}',
    '{"notes": "a door", "keep": [3.0]}',
    '{"notes": "a door", "keep": [3.5]}',
    '{"notes": "a door", "keep": [[1, ["2"]], 3]}',
    '{"notes": "a door", "keep": [[null]]}',
    '{"notes": "a door", "keep": [], "more": 1}',
    '{"notes": " ", "keep": []}',
    "{}",
    "notes",
]


def test_bench_and_mcnulty_accept_the_same_compactions():
    script = """
import json, sys
from pydantic import ValidationError
from mcnulty.tool import Compact

def read(arguments):
    try:
        compact = Compact.model_validate_json(arguments)
    except ValidationError:
        return None
    return [compact.notes, compact.keep]

print(json.dumps([read(arguments) for arguments in sys.argv[1:]]))
"""
    expected = json.loads(run_mcnulty(script, *COMPACT_ARGUMENTS))
    read = [read_compaction(call(START, 1, "call_1", COMPACT, arguments)) for arguments in COMPACT_ARGUMENTS]
    assert expected[0] == ["a door", [3, 7]]
    assert [[row.notes, list(row.keep)] if isinstance(row, Compacted) else None for row in read] == expected


def test_bench_reads_the_lines_mcnulty_adds_to_an_output():
    """An unread header or footer would hide that a call printed the same again."""
    script = """
import json
from pathlib import Path
from mcnulty.worker import Execution, KernelReply, execution

def cut(call):
    reply = {
        "call": call, "status": 0, "head": "start", "tail": "end", "cut": 9, "saved": "all",
        "kept": "", "names": "", "jobs": "", "reminders": [], "last_job": 0,
    }
    return execution(KernelReply.model_validate_json(json.dumps(reply)), Path("/out")).message

print(json.dumps([
    Execution(call=12, output="same").message,
    Execution(
        call=13, output="same", exit_code=1, kept="a (int)", jobs="1 nmap running for 3 s",
        reminders=("already a builtin helper, and del brings it back: sh: Runs a command",
                   "still defined from an earlier call with the same code: f"),
    ).message,
    Execution(call=14, output="").message,
    cut(15),
    cut(16),
]))
"""
    messages: list[str] = json.loads(run_mcnulty(script))
    rows = [
        row
        for turn, message in enumerate(messages, 1)
        for row in (
            asked(turn, turn),
            event(turn, "call", turn=turn, name=RUN, text="code", language="python"),
            event(turn, "output", turn=turn, call_index=0, text=message),
        )
    ]
    first, second, third, long, again = tell(rows).turns
    assert first.steps[0].output == Printed(text="same", call=12)
    assert second.steps[0].output
    assert (second.steps[0].output.call, second.facts.exit, second.facts.repeats) == (13, 1, 1)
    assert third.steps[0].output == Printed(text="", call=14)
    assert (long.facts.repeats, again.facts.repeats) == (None, long.facts.number)
