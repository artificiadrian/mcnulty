import json
import os
import resource
import signal
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import httpx2
import pytest
from openai import OpenAI
from pydantic import BaseModel

from mcnulty import agent
from mcnulty.agent import (
    Limits,
    StopReason,
    Worker,
    budget_used,
    correction,
    instructions,
    next_action,
)
from mcnulty.kernel.capture import OUTPUT_BYTES
from mcnulty.model import (
    Call,
    Failure,
    FunctionCall,
    FunctionCallOutput,
    Malformed,
    Message,
    Reply,
    Request,
    RequestFailed,
    Respond,
    Usage,
    decide,
)
from mcnulty.providers.base import Tokens
from mcnulty.providers.deepinfra import client as deepinfra
from mcnulty.providers.openai import client as openai
from mcnulty.providers.selection import Selection
from mcnulty.report import prepare
from mcnulty.tool import RUN, Script
from mcnulty.worker import Execution, SessionError, session
from tests.responses import (
    CALL,
    CHAT_CALL,
    CHAT_MESSAGE,
    CHAT_TOOL_CALL,
    CHAT_TOOL_CALL_ARGUMENTS,
    CHAT_USAGE,
    CHOICES,
    GPT_OSS,
    INVALID_USAGE,
    MESSAGE,
    MODEL,
    ChatRequest,
    OpenAIRequest,
    chat,
    chat_client,
    chat_client_for,
    client_for,
)

WORKSPACE = Path("/out/workspace")

CUT_OFF = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
REFUSED = dict(type="message", content=[dict(type="refusal", refusal="declined")])


def run(respond: Respond, selection: Selection, task: str, out: Path, limits: Limits, worker: Worker):
    """Prepares the folder first, as the entry point does."""
    prepare(out)
    return agent.run(respond, selection, task, out, limits, worker)


def test_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    with (
        client_for({"output": [CALL]}, {"output": [MESSAGE]}) as respond,
        session(tmp_path / "workspace") as execute,
    ):
        assert run(respond, MODEL, "calculate", tmp_path, Limits(turns=2), execute) == "completed"
    assert (tmp_path / "workspace/report.md").read_text(encoding="utf-8") == "42"
    first, second = capsys.readouterr().err.splitlines()
    assert first.startswith("turn 1: exit 0 in ")
    assert first.endswith(" s, 110 tokens, $0.00")
    assert second == "turn 2: answered, 220 tokens, $0.00"
    trace = (tmp_path / "trace.jsonl").read_text(encoding="utf-8")
    events = events_of(tmp_path)
    assert [event["turn"] for event in events] == [0, 1, 1, 1, 2, 2, 2]
    assert events[0]["instructions"] == instructions(
        MODEL.model, Limits(turns=2), (tmp_path / "workspace").resolve()
    )
    assert "You have 2 turns." in trace
    assert events[1]["input"] == [{"type": "message", "role": "user", "content": "calculate"}]
    assert events[4]["input"] == [
        {"type": "function_call_output", "call_id": "call_test", "output": "[call 1]\n42\n"},
        {"type": "message", "role": "user", "content": "Used 1 of 2 turns."},
    ]
    assert events[-1]["tokens"] == 220
    assert [event["event"] for event in events] == [
        "start",
        "request",
        "response",
        "tool_result",
        "request",
        "response",
        "finish",
    ]
    assert f'"effort": "{MODEL.effort}"' in trace
    assert '"output": "42\\n"' in trace
    assert '"tokens": 220' in trace
    assert "fixture" not in trace


def test_deepinfra_resends_the_conversation(tmp_path: Path):
    """Chat Completions keeps nothing, so each request repeats the messages, with the model's reasoning."""
    sent: list[ChatRequest] = []
    cached = CHAT_USAGE | {"prompt_tokens_details": {"cached_tokens": 20}}
    turns = (chat(CHAT_CALL, "tool_calls", usage=cached), chat(CHAT_MESSAGE, usage=cached))
    with chat_client_for(*turns, sent=sent) as respond, session(tmp_path / "workspace") as execute:
        assert run(respond, GPT_OSS, "calculate", tmp_path, Limits(), execute) == "completed"
    assert (tmp_path / "workspace/report.md").read_text(encoding="utf-8") == "42"
    first, second = sent
    system = {
        "role": "system",
        "content": instructions(GPT_OSS.model, Limits(), (tmp_path / "workspace").resolve()),
    }
    task = {"role": "user", "content": "calculate"}
    output = {"role": "tool", "tool_call_id": "call_test", "content": "[call 1]\n42\n"}
    assert first.messages == (system, task)
    used = {"role": "user", "content": "Used 1 of 200 turns."}
    assert second.messages == (system, task, CHAT_CALL, output, used)
    events = events_of(tmp_path)
    assert events[0]["model"] == "deepinfra/openai/gpt-oss-120b"
    # The trace keeps only what is new each turn, and the reply as items like any provider's.
    assert events[4]["input"] == [
        {"type": "function_call_output", "call_id": "call_test", "output": "[call 1]\n42\n"},
        {"type": "message", "role": "user", "content": "Used 1 of 200 turns."},
    ]
    assert events[2]["output"] == [
        {"type": "reasoning", "text": "Multiply."},
        {
            "type": "function_call",
            "call_id": "call_test",
            "name": "run",
            "arguments": CHAT_TOOL_CALL_ARGUMENTS,
        },
    ]
    assert events[2]["details"] == {"finish_reason": "tool_calls", "unknown_output": []}
    assert events[2]["usage"] == {
        "tokens": {"inputs": 100, "cached": 20, "written": 0, "outputs": 10},
        "details": {"reasoning_tokens": None, "estimated_cost": 0.01},
    }
    # Two turns of 80 fresh, 20 cached and 10 output tokens at DeepInfra's rates.
    assert events[-1]["usd"] == pytest.approx(2 * (80 * 0.037 + 20 * 0.019 + 10 * 0.17) / 1e6)


@pytest.mark.parametrize(
    ("turn", "reason"),
    [
        pytest.param(
            chat(CHAT_MESSAGE, "length", usage=None), StopReason.INCOMPLETE, id="length-without-usage"
        ),
        pytest.param(chat(CHAT_MESSAGE, "content_filter"), StopReason.REFUSAL, id="filtered"),
        pytest.param(chat(CHAT_MESSAGE, usage=None), StopReason.ERROR, id="missing-usage"),
        pytest.param(chat(CHAT_MESSAGE, choices=[]), StopReason.ERROR, id="no-choice"),
        pytest.param(chat(CHAT_MESSAGE, "function_call"), StopReason.ERROR, id="legacy-finish"),
        pytest.param(chat(CHAT_MESSAGE, "unknown"), StopReason.ERROR, id="unknown-finish"),
    ],
)
def test_deepinfra_failed_turn(tmp_path: Path, turn: dict[str, object], reason: StopReason):
    with chat_client_for(turn) as respond:
        assert run(respond, GPT_OSS, "calculate", tmp_path, Limits(), unexpected_call) is reason
    assert not (tmp_path / "workspace/report.md").exists()


def test_deepinfra_full_context_is_an_outcome(tmp_path: Path):
    error = {"error": {"message": "too long", "code": "context_length_exceeded"}}
    with chat_client_for(httpx2.Response(400, json=error)) as respond:
        assert run(respond, GPT_OSS, "test", tmp_path, Limits(), unexpected_call) == "context_limit"


def chat_calls(*calls: Mapping[str, object], finish_reason: str = "tool_calls") -> dict[str, object]:
    return chat(CHAT_CALL | {"tool_calls": list(calls)}, finish_reason)


def chat_function(**changes: str) -> Mapping[str, object]:
    function = {"name": "run", "arguments": CHAT_TOOL_CALL_ARGUMENTS} | changes
    return CHAT_TOOL_CALL | {"function": function}


NOT_JSON = "The arguments of your tool call were invalid. Invalid JSON: "
WRONG_SHAPE = "The arguments of your tool call were invalid. code: Field required; timeout: Field required."
UNANSWERED = "Your reply held neither a tool call nor a final answer."
SEVERAL = "Your reply held 2 tool calls, and only one is allowed."
SHORTER = "Your reply was cut off at the output limit. Write a shorter one."


@pytest.mark.parametrize(
    ("turn", "problem"),
    [
        pytest.param(chat_calls(chat_function(arguments="{")), NOT_JSON, id="not-json"),
        pytest.param(chat_calls(chat_function(arguments="{}")), WRONG_SHAPE, id="shape"),
        pytest.param(
            chat_calls(chat_function(name="apply_patch")),
            "There is no tool named 'apply_patch'.",
            id="unknown-tool",
        ),
        pytest.param(chat_calls(CHAT_TOOL_CALL, CHAT_TOOL_CALL), SEVERAL, id="several"),
        pytest.param(chat_calls(CHAT_TOOL_CALL | {"id": ""}), "Your tool call had no ID.", id="no-id"),
        pytest.param(chat(CHAT_MESSAGE | {"content": " "}), UNANSWERED, id="empty"),
        pytest.param(chat(CHAT_MESSAGE, "length"), SHORTER, id="cut-off"),
        pytest.param(chat_calls(CHAT_TOOL_CALL, finish_reason="length"), SHORTER, id="cut-call"),
    ],
)
def test_deepinfra_malformed_reply(tmp_path: Path, turn: dict[str, object], problem: str):
    """The reply is left out of the conversation, but its cost counts. The run goes on until the third."""
    sent: list[ChatRequest] = []
    with chat_client_for(turn, chat(CHAT_MESSAGE), sent=sent) as respond:
        assert run(respond, GPT_OSS, "test", tmp_path / "one", Limits(), unexpected_call) == "completed"
    assert [message["role"] for message in sent[1].messages] == ["system", "user", "user"]
    told = str(sent[1].messages[-1]["content"])
    assert told.startswith(problem)
    assert told.endswith(
        "Nothing ran. Call run once with code and timeout, or give your final answer. Used 1 of 200 turns."
    )
    events = events_of(tmp_path / "one")
    assert [event["event"] for event in events] == [
        "start", "request", "response", "rejected", "request", "response", "finish",
    ]  # fmt: skip
    assert events[-1]["tokens"] == 220
    assert (tmp_path / "one/workspace/report.md").read_bytes() == b"42"
    with chat_client_for(turn, turn, turn) as respond:
        assert run(respond, GPT_OSS, "test", tmp_path / "three", Limits(), unexpected_call) == "malformed"
    assert not (tmp_path / "three/workspace/report.md").exists()


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        pytest.param({"output": [CALL | {"arguments": "{"}]}, NOT_JSON, id="not-json"),
        pytest.param({"output": [CALL | {"arguments": "{}"}]}, WRONG_SHAPE, id="shape"),
        pytest.param(
            {"output": [CALL | {"name": "python"}]}, "There is no tool named 'python'.", id="unknown"
        ),
        pytest.param({"output": [CALL, CALL | {"call_id": "second"}]}, SEVERAL, id="several"),
        pytest.param({"output": [CALL | {"call_id": ""}]}, "Your tool call had no ID.", id="no-id"),
        pytest.param({"output": []}, UNANSWERED, id="empty"),
        pytest.param({"output": [MESSAGE | {"phase": "commentary"}]}, UNANSWERED, id="only-commentary"),
        pytest.param({"output": [MESSAGE, CALL | {"name": "x"}]}, "There is no tool", id="with-answer"),
        pytest.param({"output": [MESSAGE | {"status": "incomplete"}]}, SHORTER, id="cut-text"),
        pytest.param({"output": [MESSAGE | {"status": "in_progress"}]}, SHORTER, id="open-text"),
        pytest.param({"output": [CALL]} | CUT_OFF, SHORTER, id="cut-off"),
    ],
)
def test_openai_malformed_reply(tmp_path: Path, changes: dict[str, object], problem: str):
    """The next request continues from the last good reply and answers its call again."""
    sent: list[OpenAIRequest] = []
    turns: tuple[dict[str, object], ...] = (
        {"output": [CALL], "id": "good"},
        changes | {"id": "bad"},
        {"output": [MESSAGE]},
    )

    def work(_request: Script):
        return Execution(1, "ok\n")

    with client_for(*turns, sent=sent) as respond:
        assert run(respond, MODEL, "test", tmp_path / "one", Limits(), work) == "completed"
    assert [request.previous_response_id for request in sent] == [None, "good", "good"]
    assert sent[2].input[:2] == sent[1].input
    assert sent[2].input[0]["call_id"] == "call_test"
    assert sent[2].input[2]["content"].startswith(problem)
    with client_for(changes, changes, changes) as respond:
        assert run(respond, MODEL, "test", tmp_path / "three", Limits(), unexpected_call) == "malformed"
    assert not (tmp_path / "three/workspace/report.md").exists()


BROKEN_CALL = chat_calls(chat_function(arguments="{"))


def test_a_valid_call_resets_the_mistakes(tmp_path: Path):
    turns = (BROKEN_CALL, BROKEN_CALL, chat_calls(CHAT_TOOL_CALL)) * 2
    with chat_client_for(*turns, chat(CHAT_MESSAGE)) as respond:
        assert (
            run(respond, GPT_OSS, "test", tmp_path, Limits(), lambda _request: Execution(1, ""))
            == "completed"
        )


def test_a_mistake_counts_against_the_limits(tmp_path: Path):
    with chat_client_for(BROKEN_CALL, BROKEN_CALL) as respond:
        limits = Limits(turns=2)
        assert run(respond, GPT_OSS, "test", tmp_path / "turns", limits, unexpected_call) == "turn_limit"
    with chat_client_for(BROKEN_CALL) as respond:
        limits = Limits(usd=0.000001)
        assert run(respond, GPT_OSS, "test", tmp_path / "usd", limits, unexpected_call) == "cost_limit"


def test_the_correction_shows_little_of_a_made_up_name():
    long = FunctionCall(call_id="a", name="x" * 5000, arguments="{}")
    result = decide((long,))
    assert isinstance(result, Malformed)
    assert len(correction(result)) < 200


def test_deepinfra_unknown_error_body_raises(tmp_path: Path):
    unknown = httpx2.Response(400, text="bad gateway")
    with chat_client_for(unknown) as respond, pytest.raises(RequestFailed):
        _ = run(respond, GPT_OSS, "test", tmp_path, Limits(), unexpected_call)


@pytest.mark.parametrize("body", [{}, {"error": {"message": "overloaded"}}], ids=["empty", "error"])
def test_a_reply_without_output_is_a_failed_request(tmp_path: Path, body: dict[str, object]):
    """Status 200 with none of the fields a reply needs."""
    with chat_client_for(httpx2.Response(200, json=body)) as respond, pytest.raises(RequestFailed):
        _ = run(respond, GPT_OSS, "test", tmp_path / "deepinfra", Limits(), unexpected_call)
    with client_for(body | {"output": None}) as respond, pytest.raises(RequestFailed):
        _ = run(respond, MODEL, "test", tmp_path / "openai", Limits(), unexpected_call)


def test_deepinfra_calls_need_no_type(tmp_path: Path):
    turns = (
        chat_calls({key: value for key, value in CHAT_TOOL_CALL.items() if key != "type"}),
        chat(CHAT_MESSAGE),
    )
    with chat_client_for(*turns) as respond, session(tmp_path / "workspace") as execute:
        assert run(respond, GPT_OSS, "test", tmp_path, Limits(), execute) is StopReason.COMPLETED


@pytest.mark.parametrize("kind", ["custom", "web_search"])
def test_deepinfra_unknown_calls_are_recorded(tmp_path: Path, kind: str):
    turn = chat_calls(CHAT_TOOL_CALL, {"id": "other", "type": kind})
    with chat_client_for(turn) as respond:
        assert run(respond, GPT_OSS, "test", tmp_path, Limits(), unexpected_call) is StopReason.ERROR
    reply = events_of(tmp_path)[2]
    assert reply["details"] == {"finish_reason": "tool_calls", "unknown_output": [kind]}


def test_deepinfra_spent_proxy_budget_is_a_cost_limit(tmp_path: Path):
    error = {"error": {"message": "spent", "type": "insufficient_quota", "code": "insufficient_quota"}}
    transport = httpx2.MockTransport(lambda _request: httpx2.Response(429, json=error))
    with chat_client(transport) as client:
        respond = partial(deepinfra.respond, client)
        assert run(respond, GPT_OSS, "test", tmp_path, Limits(), unexpected_call) == "cost_limit"


def test_openai_keeps_the_conversation(tmp_path: Path):
    sent: list[OpenAIRequest] = []
    with (
        client_for({"output": [CALL]}, {"output": [MESSAGE]}, sent=sent) as respond,
        session(tmp_path / "workspace") as execute,
    ):
        assert run(respond, MODEL, "calculate", tmp_path, Limits(), execute) == "completed"
    first, second = sent
    assert first.input == ({"type": "message", "role": "user", "content": "calculate"},)
    assert first.service_tier == "default"
    assert second.previous_response_id == "resp_test"
    assert second.input == (
        {"type": "function_call_output", "call_id": "call_test", "output": "[call 1]\n42\n"},
        {"type": "message", "role": "user", "content": "Used 1 of 200 turns."},
    )


class Details(BaseModel, frozen=True):
    note: str


def test_the_loop_passes_the_whole_conversation(tmp_path: Path):
    seen: list[Request] = []
    details = Details(note="kept")
    usage = Usage(tokens=Tokens(inputs=100, cached=0, written=0, outputs=10), details=details)
    call = FunctionCall(call_id="call_test", name="run", arguments="")
    script = Script(code="print(42)", timeout=None)
    called = Reply(
        id="first",
        model="fake",
        output=(call,),
        usage=usage,
        result=Call("call_test", script),
        details=details,
    )
    refused = Reply(
        id="second", model="fake", output=(), usage=usage, result=Failure.REFUSAL, details=details
    )
    replies = iter([called, refused])

    def respond(request: Request):
        seen.append(request)
        return next(replies)

    with session(tmp_path / "workspace") as execute:
        assert run(respond, GPT_OSS, "calculate", tmp_path, Limits(), execute) == "refusal"
    first, second = seen
    assert (second.model, second.effort) == (GPT_OSS.model.name, GPT_OSS.effort)
    assert second.max_output_tokens == GPT_OSS.model.max_output_tokens
    task = Message(content="calculate")
    assert first.conversation == (task,)
    output = FunctionCallOutput(call_id="call_test", output="[call 1]\n42\n")
    assert second.conversation == (task, called, output, Message(content="Used 1 of 200 turns."))


def unexpected_call(_request: Script):
    pytest.fail("Unexpected worker call")


def test_a_report_that_is_already_there_is_refused(tmp_path: Path):
    report = tmp_path / "workspace/report.md"
    report.parent.mkdir()
    _ = report.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        prepare(tmp_path)
    assert report.read_bytes() == b"keep"
    report.unlink()
    report.symlink_to(tmp_path / "elsewhere.txt")
    with pytest.raises(FileExistsError):
        prepare(tmp_path)


def test_interrupted_work_is_preserved_without_a_report(tmp_path: Path):
    def interrupted(_request: Script) -> Execution:
        _ = (tmp_path / "workspace/draft").write_bytes(b"unfinished")
        raise KeyboardInterrupt

    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), interrupted) == "cancelled"
    assert (tmp_path / "workspace/draft").read_bytes() == b"unfinished"
    assert not (tmp_path / "workspace/report.md").exists()
    assert events_of(tmp_path)[-1]["reason"] == "cancelled"


def test_an_interrupted_run_keeps_the_draft(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    report = tmp_path / "workspace/report.md"

    def interrupted(_request: Script) -> Execution:
        _ = report.write_bytes(b"draft")
        raise KeyboardInterrupt

    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), interrupted) is StopReason.CANCELLED
    assert report.read_bytes() == b"draft"
    assert (tmp_path / "stop_reason.txt").read_bytes() == b"cancelled\n"
    assert capsys.readouterr().out == ""


def test_a_report_built_over_several_calls_survives_the_turn_limit(tmp_path: Path):
    report = tmp_path / "workspace/report.md"

    def add_finding(_request: Script):
        with report.open("ab") as stream:
            _ = stream.write(b"finding \xff\r\n")
        return Execution(0, "")

    # A call requested on the last turn never runs.
    with client_for({"output": [CALL]}, {"output": [CALL]}, {"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(turns=3), add_finding) is StopReason.TURN_LIMIT
    assert report.read_bytes() == b"finding \xff\r\n" * 2


def test_the_model_file_is_the_report(tmp_path: Path, capfdbinary: pytest.CaptureFixture[bytes]):
    report = tmp_path / "workspace/report.md"
    # The text starts after the first block read.
    text = b" " * 70_000 + b"# Findings\n\xff\n"

    def write(_request: Script):
        _ = report.write_bytes(text)
        return Execution(0, "")

    with client_for({"output": [CALL]}, {"output": [MESSAGE]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), write) is StopReason.COMPLETED
    assert report.read_bytes() == text
    assert capfdbinary.readouterr().out == text
    assert not (tmp_path / "workspace/report.md.model").exists()


def occupy(kind: str, report: Path, target: Path):
    match kind:
        case "blank":
            _ = report.write_bytes(b" \n")
        case "symlink":
            report.symlink_to(target)
        case "hardlink":
            report.hardlink_to(target)
        case "folder":
            report.mkdir()
        case _:
            os.mkfifo(report)


@pytest.mark.parametrize("kind", ["blank", "symlink", "hardlink", "folder", "pipe"])
def test_the_reply_is_the_report_without_a_usable_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
):
    report = tmp_path / "workspace/report.md"
    target = tmp_path / "other"
    _ = target.write_bytes(b"outside")

    def work(_request: Script):
        occupy(kind, report, target)
        return Execution(0, "")

    with client_for({"output": [CALL]}, {"output": [MESSAGE]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), work) is StopReason.COMPLETED
    assert capsys.readouterr().out == "42"
    assert report.read_bytes() == b"42"
    assert target.read_bytes() == b"outside"
    assert (tmp_path / "workspace/report.md.model").exists(follow_symlinks=False)


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "folder", "pipe"])
def test_a_stopped_run_leaves_only_a_plain_draft(tmp_path: Path, kind: str):
    report = tmp_path / "workspace/report.md"
    target = tmp_path / "other"
    _ = target.write_bytes(b"outside")

    def work(_request: Script):
        occupy(kind, report, target)
        return Execution(0, "")

    with client_for({"output": [CALL]}, {"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(turns=2), work) is StopReason.TURN_LIMIT
    assert not report.exists(follow_symlinks=False)
    assert target.read_bytes() == b"outside"
    assert (tmp_path / "workspace/report.md.model").exists(follow_symlinks=False)


def test_a_deleted_trace_is_restored(tmp_path: Path):
    def delete(_request: Script):
        (tmp_path / "trace.jsonl").unlink()
        return Execution(1, "")

    with client_for({"output": [CALL]}, {"output": [MESSAGE]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), delete) is StopReason.COMPLETED
    events = events_of(tmp_path)
    assert (events[0]["event"], events[-1]["reason"]) == ("start", "completed")


def test_a_full_disk_does_not_end_the_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """A file size limit refuses the trace's writes, as a full disk does."""
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)

    def fill(_request: Script):
        room = (tmp_path / "trace.jsonl").stat().st_size + 100
        resource.setrlimit(resource.RLIMIT_FSIZE, (room, limits[1]))
        return Execution(1, "x" * 12_000)

    try:
        with client_for({"output": [CALL]}, {"output": [MESSAGE]}) as respond:
            reason = run(respond, MODEL, "test", tmp_path, Limits(), fill)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
    assert reason is StopReason.COMPLETED
    assert capsys.readouterr().out == "42"


def test_turn_limit(tmp_path: Path):
    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(turns=1), unexpected_call) == "turn_limit"


def test_prompt_states_every_limit():
    assert "You have 200 turns." in instructions(MODEL.model, Limits(), WORKSPACE)
    both = instructions(MODEL.model, Limits(turns=9, minutes=30, usd=2.5), WORKSPACE)
    assert "You have 9 turns, 30 minutes and $2.50 of model spending." in both


def test_cost_limit_stops_between_turns(tmp_path: Path):
    calls: list[Script] = []

    def record(request: Script):
        calls.append(request)
        return Execution(1, "ok\n")

    # One response at the fixture's usage costs $0.00001345, so the second turn is never requested.
    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(usd=0.00001), record) == "cost_limit"
    assert len(calls) == 1
    assert events_of(tmp_path)[-1]["usd"] == 0.00001345


def test_time_limit_cuts_calls_and_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    clock = [0.0]
    monkeypatch.setattr(agent, "monotonic", lambda: clock[0])
    timeouts: list[int] = []

    def slow(request: Script):
        timeouts.append(request.seconds)
        clock[0] += 61
        return Execution(1, "ok\n")

    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(minutes=1), slow) == "time_limit"
    # The model asked for the default 300 seconds; only the 60 left were granted.
    assert timeouts == [60]


def test_a_model_request_ends_with_the_run(tmp_path: Path):
    """The real SDK retries a request that timed out, so its own limit would not end the run."""

    def stall(_request: httpx2.Request) -> httpx2.Response:
        time.sleep(30)
        raise AssertionError

    before = signal.getsignal(signal.SIGALRM)
    with httpx2.Client(transport=httpx2.MockTransport(stall)) as http:
        respond = partial(openai.respond, OpenAI(api_key="fixture", http_client=http))
        started = time.monotonic()
        with pytest.raises(agent.TimeUp), agent.until(started + 0.5):
            _ = respond(Request(MODEL.model.name, MODEL.effort, 100, "", (Message(content="test"),)))
    assert time.monotonic() - started < 5
    assert signal.getsignal(signal.SIGALRM) is before
    assert signal.getitimer(signal.ITIMER_REAL) == (0, 0)

    def respond_late(_request: Request) -> Reply:
        raise agent.TimeUp

    def unused(_request: Script) -> Execution:
        raise AssertionError

    assert run(respond_late, MODEL, "test", tmp_path, Limits(minutes=1), unused) == "time_limit"


@contextmanager
def refusing_client(status: int, code: str, requests: list[httpx2.Request]) -> Generator[Respond]:
    def refuse(request: httpx2.Request):
        requests.append(request)
        error = {"error": {"message": "refused", "type": code, "code": code}}
        return httpx2.Response(status, json=error, headers={"x-should-retry": "false"})

    http = httpx2.Client(transport=httpx2.MockTransport(refuse))
    with OpenAI(api_key="fixture", http_client=http) as client:
        yield partial(openai.respond, client)


def test_spent_quota_is_a_cost_limit(tmp_path: Path):
    """The caller's budget ends the run as an outcome, after one request despite the client's retries."""
    requests: list[httpx2.Request] = []
    with refusing_client(429, "insufficient_quota", requests) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) == "cost_limit"
    assert len(requests) == 1
    assert events_of(tmp_path)[-1]["reason"] == "cost_limit"


def test_other_rate_limits_are_errors(tmp_path: Path):
    with refusing_client(429, "rate_limit_exceeded", []) as respond, pytest.raises(RequestFailed):
        _ = run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call)
    assert events_of(tmp_path)[-1]["reason"] == "error"


def test_full_context_is_an_outcome(tmp_path: Path):
    with refusing_client(400, "context_length_exceeded", []) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) == "context_limit"


def test_other_bad_requests_are_errors(tmp_path: Path):
    with refusing_client(400, "invalid_value", []) as respond, pytest.raises(RequestFailed):
        _ = run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call)


def test_lost_interpreter_is_an_outcome(tmp_path: Path):
    def lose(_request: Script) -> Execution:
        raise SessionError

    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), lose) == "interpreter_lost"


def test_refusal(tmp_path: Path):
    with client_for({"output": [REFUSED]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) == "refusal"


SEARCH = {"type": "web_search_call", "id": "ws_test", "status": "completed", "action": {"type": "search"}}


def test_report_excludes_intermediate_messages(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    update = MESSAGE | {"phase": "commentary", "content": [{"type": "output_text", "text": "Checking."}]}
    final = MESSAGE | {"phase": "final_answer"}
    with client_for({"output": [update, final]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(turns=1), unexpected_call) == "completed"
    assert capsys.readouterr().out == "42"
    assert (tmp_path / "workspace/report.md").read_bytes() == b"42"
    assert events_of(tmp_path)[2]["output"] == [
        {
            "type": "output_text",
            "text": "Checking.",
            "details": {"phase": "commentary", "status": "completed"},
        },
        {
            "type": "output_text",
            "text": "42",
            "details": {"phase": "final_answer", "status": "completed"},
        },
    ]


def test_unknown_output_items_are_recorded(tmp_path: Path):
    with client_for({"output": [MESSAGE, SEARCH]}) as respond:
        assert run(respond, MODEL, "calculate", tmp_path, Limits(), unexpected_call) is StopReason.ERROR
    events = events_of(tmp_path)
    [reply] = [event for event in events if event["event"] == "response"]
    assert reply["details"] == {
        "status": "completed", "service_tier": None, "error": None, "unknown_output": ["web_search_call"],
    }  # fmt: skip
    assert reply["usage"] == {
        "tokens": {"inputs": 100, "cached": 20, "written": 10, "outputs": 10},
        "details": {"reasoning_tokens": 2},
    }


def test_openai_unknown_message_part_is_recorded(tmp_path: Path):
    part = {"type": "output_audio", "data": "AAAA"}
    with client_for({"output": [MESSAGE | {"content": [part]}]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) is StopReason.ERROR
    reply = events_of(tmp_path)[2]
    assert reply["output"] == []
    assert reply["details"] == {
        "status": "completed", "service_tier": None, "error": None,
        "unknown_output": ["output_audio in a message"],
    }  # fmt: skip


def test_openai_unknown_phase_is_recorded(tmp_path: Path):
    with client_for({"output": [MESSAGE | {"phase": "draft"}]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) is StopReason.ERROR
    events = events_of(tmp_path)
    assert events[2]["output"] == [{"type": "output_text", "text": "42", "details": None}]
    assert events[2]["details"] == {
        "status": "completed",
        "service_tier": None,
        "error": None,
        "unknown_output": ["message in phase 'draft', status 'completed'"],
    }
    assert events[-1]["tokens"] == 110


def test_openai_usage_without_details(tmp_path: Path):
    usage = {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}
    with client_for({"output": [MESSAGE], "usage": usage}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) is StopReason.COMPLETED
    assert events_of(tmp_path)[2]["usage"] == {
        "tokens": {"inputs": 100, "cached": 0, "written": 0, "outputs": 10},
        "details": {"reasoning_tokens": None},
    }


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        pytest.param({"usage": None}, StopReason.ERROR, id="missing-usage"),
        pytest.param({"usage": INVALID_USAGE, "output": [CALL]}, StopReason.ERROR, id="impossible-cache"),
        pytest.param({"status": "failed"}, StopReason.ERROR, id="failed"),
        pytest.param({"status": "incomplete"}, StopReason.INCOMPLETE, id="incomplete"),
        pytest.param(CUT_OFF | {"usage": None}, StopReason.INCOMPLETE, id="cut-off-without-usage"),
        pytest.param(
            {"status": "incomplete", "incomplete_details": {"reason": "content_filter"}},
            StopReason.INCOMPLETE,
            id="content-filter",
        ),
        pytest.param(CUT_OFF | {"output": [REFUSED]}, StopReason.REFUSAL, id="cut-off-refusal"),
    ],
)
def test_failed_turn(tmp_path: Path, changes: dict[str, object], reason: StopReason):
    with client_for({"output": [MESSAGE]} | changes) as respond:
        assert run(respond, MODEL, "calculate", tmp_path, Limits(), unexpected_call) is reason

    assert not (tmp_path / "workspace/report.md").exists()
    events = events_of(tmp_path)
    assert [event["event"] for event in events].count("finish") == 1
    finish = events[-1]
    assert finish["event"] == "finish"
    assert finish["reason"] == reason
    assert finish["tokens"] == (0 if "usage" in changes else 110)


@pytest.mark.parametrize("failure", list(Failure))
def test_every_model_failure_stops_the_run(failure: Failure):
    assert next_action(failure, 1, Limits(), 0) is StopReason(failure.value)


@pytest.mark.parametrize(
    ("limits", "seconds", "usd", "text"),
    [
        (Limits(), 30, 0.5, "Used 3 of 200 turns."),
        (
            Limits(turns=10, minutes=20, usd=5),
            300,
            0.314,
            "Used 3 of 10 turns, 5 of 20 minutes and $0.31 of $5.00.",
        ),
        (Limits(usd=2), 0, 1, "Used 3 of 200 turns and $1.00 of $2.00."),
    ],
)
def test_budget_names_only_the_limits_set(limits: Limits, seconds: float, usd: float, text: str):
    assert budget_used(limits, 3, seconds, usd) == text


@pytest.mark.parametrize("choice", CHOICES, ids=[choice.id for choice in CHOICES])
def test_prompt_names_the_model(choice: Selection):
    model = choice.model
    assert f"\nYou are powered by the model {model.name}.\n" in instructions(model, Limits(), WORKSPACE)


def test_prompt_gives_full_paths():
    text = instructions(MODEL.model, Limits(), WORKSPACE)
    assert "Your workspace is the folder /out/workspace. " in text
    assert "/out/workspace/calls/0012.out" in text
    assert "Keep your report in /out/workspace/report.md. " in text
    assert "WORKSPACE" not in text + RUN.description


def test_prompt_states_the_output_cap():
    assert f"at most {OUTPUT_BYTES // 1024} KiB" in instructions(MODEL.model, Limits(), WORKSPACE)


def test_prompt_lines_end_sentences():
    """A line break inside a sentence is noise to the model."""
    lines = instructions(MODEL.model, Limits(turns=9, minutes=30, usd=2.5), WORKSPACE).splitlines()
    assert [line for line in lines if not line.endswith(".")] == []


def events_of(tmp_path: Path) -> list[dict[str, object]]:
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def python_turn(code: str) -> dict[str, object]:
    return {"output": [CALL | {"arguments": json.dumps({"code": code, "timeout": None})}]}


def test_report_stays_at_workspace_root(tmp_path: Path):
    out = tmp_path / "custom"
    turns: tuple[dict[str, object], ...] = (
        python_turn("import os; os.mkdir('sub'); os.chdir('sub')"),
        {"output": [MESSAGE]},
    )
    with client_for(*turns) as respond, session(out / "workspace") as execute:
        assert run(respond, MODEL, "test", out, Limits(turns=2), execute) == "completed"
    assert (out / "workspace/report.md").read_bytes() == b"42"
    assert not (out / "workspace/sub/report.md").exists()


def test_sh_runs_a_command(tmp_path: Path):
    """sh() runs bash and echoes its output, and a final answer after it ends the run."""
    with (
        client_for(python_turn("sh('echo 42')"), {"output": [MESSAGE]}) as respond,
        session(tmp_path / "workspace") as execute,
    ):
        assert run(respond, MODEL, "calculate", tmp_path, Limits(turns=2), execute) == "completed"
    events = events_of(tmp_path)
    # The start event declares the one tool.
    assert events[0]["tools"] == [
        {"name": "run", "description": RUN.description, "parameters": Script.model_json_schema()}
    ]
    [result] = [event for event in events if event["event"] == "tool_result"]
    assert (result["tool"], result["output"], result["exit_code"]) == ("run", "42\n", 0)
    # The helpers are not listed as the model's names.
    assert events[4]["input"] == [
        {"type": "function_call_output", "call_id": "call_test", "output": "[call 1]\n42\n"},
        {"type": "message", "role": "user", "content": "Used 1 of 2 turns."},
    ]


def test_sh_and_python_share_the_working_folder(tmp_path: Path):
    """sh() writes a file in the current folder and Python reads it back."""
    turns: tuple[dict[str, object], ...] = (
        python_turn("sh('echo saved > note')"),
        python_turn("print(open('note').read().strip())"),
        {"output": [MESSAGE]},
    )
    with client_for(*turns) as respond, session(tmp_path / "workspace") as execute:
        assert run(respond, MODEL, "task", tmp_path, Limits(), execute) == "completed"
    results = [event for event in events_of(tmp_path) if event["event"] == "tool_result"]
    assert [result["output"] for result in results] == ["", "saved\n"]


def test_child_exit_status_is_apart_from_the_call(tmp_path: Path):
    """A failing command is a result the model sees, and the Python call itself still succeeds."""
    with (
        client_for(python_turn("sh('exit 3')"), {"output": [MESSAGE]}) as respond,
        session(tmp_path / "workspace") as execute,
    ):
        assert run(respond, MODEL, "task", tmp_path, Limits(), execute) == "completed"
    [result] = [event for event in events_of(tmp_path) if event["event"] == "tool_result"]
    assert (result["exit_code"], result["output"]) == (0, "[exit 3]\n")
