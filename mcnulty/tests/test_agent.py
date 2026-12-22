import json
from collections.abc import Generator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import httpx
import httpx2
import pytest
from catalog import Tokens
from groq import BadRequestError as GroqBadRequestError
from openai import BadRequestError, OpenAI, RateLimitError
from pydantic import BaseModel

from mcnulty import agent
from mcnulty.agent import Limits, StopReason, budget_used, instructions, next_action, run
from mcnulty.kernel import OUTPUT_BYTES
from mcnulty.model import (
    RUN_HELP,
    TOOLS,
    Call,
    Failure,
    FunctionCall,
    FunctionCallOutput,
    Message,
    Reply,
    Request,
    Respond,
    ToolName,
    Usage,
)
from mcnulty.providers import groq, openai
from mcnulty.worker import Execution, Script, SessionError, session
from tests.responses import (
    CALL,
    CHAT_CALL,
    CHAT_MESSAGE,
    CHAT_TOOL_CALL,
    CHAT_TOOL_CALL_ARGUMENTS,
    CHAT_USAGE,
    GROQ,
    INVALID_USAGE,
    MESSAGE,
    MODEL,
    ChatRequest,
    OpenAIRequest,
    chat,
    chat_client_for,
    client_for,
    groq_client,
)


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
    events: list[dict[str, object]] = [json.loads(line) for line in trace.splitlines()]
    assert [event["turn"] for event in events] == [0, 1, 1, 1, 2, 2, 2]
    assert events[0]["instructions"] == instructions(Limits(turns=2))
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


def test_groq_resends_the_conversation(tmp_path: Path):
    """Chat Completions keeps nothing, so each request repeats the messages, with the model's reasoning."""
    sent: list[ChatRequest] = []
    cached = CHAT_USAGE | {"prompt_tokens_details": {"cached_tokens": 20}}
    turns = (chat(CHAT_CALL, "tool_calls", usage=cached), chat(CHAT_MESSAGE, usage=cached))
    with chat_client_for(*turns, sent=sent) as respond, session(tmp_path / "workspace") as execute:
        assert run(respond, GROQ, "calculate", tmp_path, Limits(), execute) == "completed"
    assert (tmp_path / "workspace/report.md").read_text(encoding="utf-8") == "42"
    first, second = sent
    system = {"role": "system", "content": instructions(Limits())}
    task = {"role": "user", "content": "calculate"}
    output = {"role": "tool", "tool_call_id": "call_test", "content": "[call 1]\n42\n"}
    assert first.messages == (system, task)
    used = {"role": "user", "content": "Used 1 of 200 turns."}
    assert second.messages == (system, task, CHAT_CALL, output, used)
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(line) for line in lines]
    assert events[0]["model"] == "groq/openai/gpt-oss-120b"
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
    # Groq's own fields are kept.
    assert events[2]["details"] == {
        "finish_reason": "tool_calls", "system_fingerprint": None, "x_groq_id": "req_test",
    }  # fmt: skip
    assert events[2]["usage"] == {
        "tokens": {"inputs": 100, "cached": 20, "written": 0, "outputs": 10},
        "details": {
            "reasoning_tokens": None, "queue_time": 0.01, "prompt_time": None, "completion_time": None,
            "total_time": None,
        },
    }  # fmt: skip
    # Two turns of 80 fresh, 20 cached and 10 output tokens at Groq's rates.
    assert events[-1]["usd"] == pytest.approx(2 * (80 * 0.33 + 20 * 0.165 + 10 * 0.71) / 1e6)


@pytest.mark.parametrize(
    ("turn", "reason"),
    [
        pytest.param(chat(CHAT_MESSAGE, "length"), StopReason.INCOMPLETE, id="length"),
        pytest.param(chat(CHAT_MESSAGE, "content_filter"), StopReason.REFUSAL, id="filtered"),
        pytest.param(chat(CHAT_MESSAGE | {"content": " "}), StopReason.ERROR, id="empty-answer"),
        pytest.param(chat(CHAT_MESSAGE, usage=None), StopReason.ERROR, id="missing-usage"),
        pytest.param(chat(CHAT_MESSAGE, choices=[]), StopReason.ERROR, id="no-choice"),
        pytest.param(chat(CHAT_MESSAGE, "function_call"), StopReason.ERROR, id="legacy-finish"),
        pytest.param(chat(CHAT_MESSAGE, "unknown"), StopReason.ERROR, id="unknown-finish"),
        pytest.param(
            chat(CHAT_CALL | {"tool_calls": [CHAT_TOOL_CALL, CHAT_TOOL_CALL]}, "tool_calls"),
            StopReason.ERROR,
            id="multiple-calls",
        ),
    ],
)
def test_groq_failed_turn(tmp_path: Path, turn: dict[str, object], reason: StopReason):
    with chat_client_for(turn) as respond:
        assert run(respond, GROQ, "calculate", tmp_path, Limits(), unexpected_call) is reason
    assert not (tmp_path / "workspace/report.md").exists()


def test_groq_invalid_arguments(tmp_path: Path):
    broken = CHAT_TOOL_CALL | {"function": {"name": "run", "arguments": "{}"}}
    with chat_client_for(chat(CHAT_CALL | {"tool_calls": [broken]}, "tool_calls")) as respond:
        assert run(respond, GROQ, "test", tmp_path, Limits(), unexpected_call) == "invalid_arguments"


def test_groq_full_context_is_an_outcome(tmp_path: Path):
    """Groq names no error code for a full context, only the field and a message."""
    message = "Please reduce the length of the messages or completion."
    error = {"error": {"message": message, "type": "invalid_request_error", "param": "messages"}}
    transport = httpx.MockTransport(lambda _request: httpx.Response(400, json=error))
    with groq_client(transport) as client:
        respond = partial(groq.respond, client)
        assert run(respond, GROQ, "test", tmp_path, Limits(), unexpected_call) == "context_limit"


def test_groq_rejected_call_is_reported_to_the_model(tmp_path: Path):
    """Groq answers 400 when the model's tool-call arguments are not JSON. The run goes on."""
    error = {
        "error": {
            "message": "Failed to parse tool call arguments as JSON",
            "type": "invalid_request_error",
            "code": "tool_use_failed",
            "failed_generation": "{",
        }
    }
    sent: list[ChatRequest] = []
    with chat_client_for(httpx.Response(400, json=error), chat(CHAT_MESSAGE), sent=sent) as respond:
        assert run(respond, GROQ, "test", tmp_path, Limits(), unexpected_call) == "completed"
    assert sent[1].messages[-1] == {"role": "user", "content": f"{agent.REJECTED} Used 1 of 200 turns."}
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["event"] for line in lines] == [
        "start", "request", "rejected", "request", "response", "finish",
    ]  # fmt: skip


def test_groq_rejected_call_counts_as_a_turn(tmp_path: Path):
    error = {"error": {"message": "invalid", "type": "invalid_request_error", "code": "tool_use_failed"}}
    rejected = httpx.Response(400, json=error)
    with chat_client_for(rejected, rejected) as respond:
        assert run(respond, GROQ, "test", tmp_path, Limits(turns=2), unexpected_call) == "turn_limit"


def test_groq_unknown_error_body_raises(tmp_path: Path):
    unknown = httpx.Response(400, text="bad gateway")
    with chat_client_for(unknown) as respond, pytest.raises(GroqBadRequestError):
        _ = run(respond, GROQ, "test", tmp_path, Limits(), unexpected_call)


def test_groq_spent_proxy_budget_is_a_cost_limit(tmp_path: Path):
    error = {"error": {"message": "spent", "type": "insufficient_quota", "code": "insufficient_quota"}}
    transport = httpx.MockTransport(lambda _request: httpx.Response(429, json=error))
    with groq_client(transport) as client:
        respond = partial(groq.respond, client)
        assert run(respond, GROQ, "test", tmp_path, Limits(), unexpected_call) == "cost_limit"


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
        result=Call("call_test", ToolName.RUN, script),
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
        assert run(respond, GROQ, "calculate", tmp_path, Limits(), execute) == "refusal"
    first, second = seen
    assert (second.model, second.effort, second.max_output_tokens) == (GROQ.name, GROQ.effort, 65_536)
    task = Message(content="calculate")
    assert first.conversation == (task,)
    output = FunctionCallOutput(call_id="call_test", output="[call 1]\n42\n")
    assert second.conversation == (task, called, output, Message(content="Used 1 of 200 turns."))


def unexpected_call(_request: Script):
    pytest.fail("Unexpected worker call")


def test_answer_never_replaces_a_file(tmp_path: Path):
    target = tmp_path / "elsewhere.txt"
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace/report.md").symlink_to(target)
    with client_for({"output": [MESSAGE]}) as respond, pytest.raises(FileExistsError):
        _ = run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call)
    assert not target.exists()
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(line) for line in lines]
    assert events[-1]["reason"] == "error"


def test_report_preserves_existing_file(tmp_path: Path):
    report = tmp_path / "workspace/report.md"
    report.parent.mkdir()
    _ = report.write_bytes(b"keep")
    with client_for({"output": [MESSAGE]}) as respond, pytest.raises(FileExistsError):
        _ = run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call)
    assert report.read_bytes() == b"keep"
    assert list(report.parent.iterdir()) == [report]
    assert (tmp_path / "stop_reason.txt").read_bytes() == b"error\n"


def test_report_rejects_linked_workspace(tmp_path: Path):
    other = tmp_path / "other"
    other.mkdir()
    (tmp_path / "workspace").symlink_to(other, target_is_directory=True)
    with client_for({"output": [MESSAGE]}) as respond, pytest.raises(OSError, match="workspace"):
        _ = run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call)
    assert not list(other.iterdir())
    assert events_of(tmp_path)[-1]["reason"] == "error"


def test_interrupted_work_is_preserved_without_a_report(tmp_path: Path):
    def interrupted(_request: Script) -> Execution:
        _ = (tmp_path / "workspace/draft").write_bytes(b"unfinished")
        raise KeyboardInterrupt

    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), interrupted) == "cancelled"
    assert (tmp_path / "workspace/draft").read_bytes() == b"unfinished"
    assert not (tmp_path / "workspace/report.md").exists()
    assert events_of(tmp_path)[-1]["reason"] == "cancelled"


def test_interrupted_worker_cannot_claim_the_report_path(tmp_path: Path):
    report = tmp_path / "workspace/report.md"

    def interrupted(_request: Script) -> Execution:
        _ = report.write_bytes(b"draft")
        raise KeyboardInterrupt

    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), interrupted) is StopReason.CANCELLED
    assert not report.exists()
    assert (tmp_path / "workspace/report.md.model").read_bytes() == b"draft"


@pytest.mark.parametrize("linked", [True, False])
def test_a_model_file_at_the_report_path_moves_aside(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], linked: bool
):
    report = tmp_path / "workspace/report.md"
    target = tmp_path / "other"

    def occupy(_request: Script):
        if linked:
            report.symlink_to(target)
        else:
            _ = report.write_bytes(b"draft")
        return Execution(1, "")

    with client_for({"output": [CALL]}, {"output": [MESSAGE]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), occupy) is StopReason.COMPLETED
    assert capsys.readouterr().out == "42"
    assert not target.exists()
    assert report.read_bytes() == b"42"
    moved = tmp_path / "workspace/report.md.model"
    assert moved.is_symlink() if linked else moved.read_bytes() == b"draft"


def test_a_deleted_trace_is_restored(tmp_path: Path):
    def delete(_request: Script):
        (tmp_path / "trace.jsonl").unlink()
        return Execution(1, "")

    with client_for({"output": [CALL]}, {"output": [MESSAGE]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), delete) is StopReason.COMPLETED
    events = events_of(tmp_path)
    assert (events[0]["event"], events[-1]["reason"]) == ("start", "completed")


def test_turn_limit(tmp_path: Path):
    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(turns=1), unexpected_call) == "turn_limit"


def test_prompt_states_every_limit():
    assert "You have 200 turns." in instructions(Limits())
    both = instructions(Limits(turns=9, minutes=30, usd=2.5))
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
    events = [
        json.loads(line) for line in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert events[-1]["usd"] == 0.00001345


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
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(line) for line in lines]
    assert events[-1]["reason"] == "cost_limit"


def test_other_rate_limits_are_errors(tmp_path: Path):
    with refusing_client(429, "rate_limit_exceeded", []) as respond, pytest.raises(RateLimitError):
        _ = run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call)
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(line) for line in lines]
    assert events[-1]["reason"] == "error"


def test_full_context_is_an_outcome(tmp_path: Path):
    with refusing_client(400, "context_length_exceeded", []) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) == "context_limit"


def test_other_bad_requests_are_errors(tmp_path: Path):
    with refusing_client(400, "invalid_value", []) as respond, pytest.raises(BadRequestError):
        _ = run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call)


def test_lost_interpreter_is_an_outcome(tmp_path: Path):
    def lose(_request: Script) -> Execution:
        raise SessionError

    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), lose) == "interpreter_lost"


def test_invalid_arguments(tmp_path: Path):
    with client_for({"output": [CALL | {"arguments": "{}"}]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) == "invalid_arguments"


def test_refusal(tmp_path: Path):
    message = dict(type="message", content=[dict(type="refusal", refusal="declined")])
    with client_for({"output": [message]}) as respond:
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
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(line) for line in lines]
    [reply] = [event for event in events if event["event"] == "response"]
    assert reply["details"] == {
        "status": "completed", "service_tier": None, "unknown_output": ["web_search_call"],
    }  # fmt: skip
    assert reply["usage"] == {
        "tokens": {"inputs": 100, "cached": 20, "written": 10, "outputs": 10},
        "details": {"reasoning_tokens": 2},
    }


def test_groq_null_cache_counts_are_zero(tmp_path: Path):
    usage = CHAT_USAGE | {"prompt_tokens_details": {"cached_tokens": None}}
    with chat_client_for(chat(CHAT_MESSAGE, usage=usage)) as respond:
        assert run(respond, GROQ, "calculate", tmp_path, Limits(), unexpected_call) is StopReason.COMPLETED


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        pytest.param({"output": [CALL | {"name": "unknown"}]}, StopReason.ERROR, id="unknown-tool"),
        pytest.param({"output": [CALL, CALL | {"call_id": "second"}]}, StopReason.ERROR, id="multiple-calls"),
        pytest.param({"usage": None}, StopReason.ERROR, id="missing-usage"),
        pytest.param({"usage": INVALID_USAGE, "output": [CALL]}, StopReason.ERROR, id="impossible-cache"),
        pytest.param({"status": "failed"}, StopReason.ERROR, id="failed"),
        pytest.param({"status": "incomplete"}, StopReason.INCOMPLETE, id="incomplete"),
        ({"output": [MESSAGE | {"phase": "commentary"}]}, StopReason.INCOMPLETE),
        ({"output": [MESSAGE | {"status": "incomplete"}]}, StopReason.INCOMPLETE),
        ({"output": [MESSAGE | {"status": "in_progress"}]}, StopReason.INCOMPLETE),
        pytest.param({"output": [MESSAGE, SEARCH]}, StopReason.ERROR, id="unknown-item"),
    ],
)
def test_failed_turn(tmp_path: Path, changes: dict[str, object], reason: StopReason):
    with client_for({"output": [MESSAGE]} | changes) as respond:
        assert run(respond, MODEL, "calculate", tmp_path, Limits(), unexpected_call) is reason

    assert not (tmp_path / "workspace/report.md").exists()
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(line) for line in lines]
    assert [event["event"] for event in events].count("finish") == 1
    finish = events[-1]
    assert finish["event"] == "finish"
    assert finish["reason"] == reason
    assert finish["tokens"] == (0 if "usage" in changes else 110)


@pytest.mark.parametrize("failure", list(Failure))
def test_every_model_failure_stops_the_run(failure: Failure):
    assert next_action(failure, 1, Limits()) is StopReason(failure.value)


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


def test_prompt_states_the_output_cap():
    assert f"at most {OUTPUT_BYTES // 1024} KiB" in instructions(Limits())


def test_prompt_lines_end_sentences():
    """A line break inside a sentence is noise to the model."""
    lines = instructions(Limits(turns=9, minutes=30, usd=2.5)).splitlines()
    assert [line for line in lines if not line.endswith(".")] == []


def test_every_failure_is_a_stop_reason():
    assert {failure.value for failure in Failure} <= {reason.value for reason in StopReason}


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
    assert [tool.name for tool in TOOLS] == ["run"]
    assert events[0]["tools"] == [
        {"name": "run", "description": RUN_HELP, "parameters": Script.model_json_schema()}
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
