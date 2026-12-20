import json
from collections.abc import Generator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import httpx
import httpx2
import pytest
from catalog import Pricing, Tokens, cost
from groq import BadRequestError as GroqBadRequestError
from openai import BadRequestError, OpenAI, RateLimitError
from pydantic import BaseModel

from mcnulty import agent
from mcnulty.agent import Limits, StopReason, budget_used, instructions, next_action, run
from mcnulty.interpreter.kernel import OUTPUT_BYTES
from mcnulty.interpreter.tool import Execution, Script
from mcnulty.interpreter.worker import SessionError, session
from mcnulty.model import (
    Answer,
    Call,
    Failure,
    FunctionCall,
    FunctionCallOutput,
    Message,
    OutputText,
    Reply,
    Request,
    Respond,
    Usage,
    latest,
)
from mcnulty.providers import groq, openai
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
    USAGE,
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
    assert (tmp_path / "answer.txt").read_text(encoding="utf-8") == "42"
    assert (tmp_path / "stop_reason.txt").read_text(encoding="utf-8") == "completed\n"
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
        {"type": "function_call_output", "call_id": "call_test", "output": "42\n"},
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
    assert (tmp_path / "answer.txt").read_text(encoding="utf-8") == "42"
    first, second = sent
    system = {"role": "system", "content": instructions(Limits())}
    task = {"role": "user", "content": "calculate"}
    output = {"role": "tool", "tool_call_id": "call_test", "content": "42\n"}
    assert first.messages == (system, task)
    used = {"role": "user", "content": "Used 1 of 200 turns."}
    assert second.messages == (system, task, CHAT_CALL, output, used)
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(line) for line in lines]
    assert events[0]["model"] == "groq/openai/gpt-oss-120b"
    # The trace keeps only what is new each turn, and the reply as items like any provider's.
    assert events[4]["input"] == [
        {"type": "function_call_output", "call_id": "call_test", "output": "42\n"},
        {"type": "message", "role": "user", "content": "Used 1 of 200 turns."},
    ]
    assert events[2]["output"] == [
        {"type": "reasoning", "text": "Multiply."},
        {
            "type": "function_call",
            "call_id": "call_test",
            "name": "run_python",
            "arguments": CHAT_TOOL_CALL_ARGUMENTS,
        },
    ]
    # Groq's own fields are kept.
    assert events[2]["x_groq_id"] == "req_test"
    assert events[2]["usage"] == {
        "input_tokens": 100, "cached_tokens": 20, "cache_write_tokens": 0, "output_tokens": 10,
        "reasoning_tokens": None, "queue_time": 0.01, "prompt_time": None, "completion_time": None,
        "total_time": None,
    }  # fmt: skip
    # Two turns of 80 fresh, 20 cached and 10 output tokens at Groq's rates.
    assert events[-1]["usd"] == pytest.approx(2 * (80 * 0.15 + 20 * 0.075 + 10 * 0.60) / 1e6)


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
    assert not (tmp_path / "answer.txt").exists()


def test_groq_keeps_both_choices_but_rejects_the_reply():
    choices = [
        {"index": i, "finish_reason": "stop", "message": CHAT_MESSAGE | {"content": text}}
        for i, text in enumerate(("first", "second"))
    ]
    request = Request(GROQ.name, GROQ.effort, GROQ.terms.max_output_tokens, instructions(Limits()), ())
    with chat_client_for({"choices": choices}) as respond:
        reply = respond(request)
    assert isinstance(reply, groq.Reply)
    assert reply.result is Failure.ERROR
    assert reply.finish_reason is None
    assert reply.output == (OutputText(text="first"), OutputText(text="second"))


def test_groq_invalid_arguments(tmp_path: Path):
    broken = CHAT_TOOL_CALL | {"function": {"name": "run_python", "arguments": "{}"}}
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
        {"type": "function_call_output", "call_id": "call_test", "output": "42\n"},
        {"type": "message", "role": "user", "content": "Used 1 of 200 turns."},
    )


def test_latest_includes_inputs_after_rejected_calls():
    first = Reply(id="first", model="fake", output=(), usage=None, result=Failure.ERROR)
    second = Reply(id="second", model="fake", output=(), usage=None, result=Failure.ERROR)
    task = Message(content="calculate")
    rejected = Message(content=agent.REJECTED)
    output = FunctionCallOutput(call_id="call_test", output="42")
    assert latest((task, rejected)) == (None, (task, rejected))
    assert latest((task, first, output, second, output, rejected)) == (second, (output, rejected))


def test_the_loop_passes_the_whole_conversation(tmp_path: Path):
    seen: list[Request] = []
    usage = Usage(counts=Tokens(inputs=100, cached=0, written=0, outputs=10))
    call = FunctionCall(call_id="call_test", name="run_python", arguments="")
    script = Script(code="print(42)", timeout=None)
    called = Reply(id="first", model="fake", output=(call,), usage=usage, result=Call("call_test", script))
    refused = Reply(id="second", model="fake", output=(), usage=usage, result=Failure.REFUSAL)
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
    output = FunctionCallOutput(call_id="call_test", output="42\n")
    assert second.conversation == (task, called, output, Message(content="Used 1 of 200 turns."))


def unexpected_call(_script: Script):
    pytest.fail("Unexpected worker call")


def test_answer_never_replaces_a_file(tmp_path: Path):
    target = tmp_path / "elsewhere.txt"
    (tmp_path / "answer.txt").symlink_to(target)
    with client_for({"output": [MESSAGE]}) as respond, pytest.raises(FileExistsError):
        _ = run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call)
    assert not target.exists()
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(line) for line in lines]
    assert events[-1]["reason"] == "error"
    assert (tmp_path / "stop_reason.txt").read_text(encoding="utf-8") == "error\n"


def test_optional_stop_report_never_follows_a_link_or_changes_an_outcome(tmp_path: Path):
    target = tmp_path / "elsewhere.txt"
    (tmp_path / "stop_reason.txt").symlink_to(target)
    with client_for({"output": [MESSAGE]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) is StopReason.COMPLETED
    assert not target.exists()


def test_turn_limit(tmp_path: Path):
    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(turns=1), unexpected_call) == "turn_limit"
    assert (tmp_path / "stop_reason.txt").read_text(encoding="utf-8") == "turn_limit\n"


def test_prompt_states_every_limit():
    assert "You have 200 turns." in instructions(Limits())
    both = instructions(Limits(turns=9, minutes=30, usd=2.5))
    assert "You have 9 turns, 30 minutes and $2.50 of model spending." in both


def test_cost_limit_stops_between_turns(tmp_path: Path):
    calls: list[Script] = []

    def record(script: Script):
        calls.append(script)
        return Execution("ok\n")

    # One response at the fixture's usage costs $0.00001345, so the second turn is never requested.
    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(usd=0.00001), record) == "cost_limit"
    assert len(calls) == 1
    events = [
        json.loads(line) for line in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert events[-1]["usd"] == 0.00001345


def test_cost_limit_stops_at_exactly_ten_cents(tmp_path: Path):
    sent: list[OpenAIRequest] = []
    usage = {"input_tokens": 50_000, "output_tokens": 10_000, "total_tokens": 60_000}
    penny: dict[str, object] = {"output": [CALL], "usage": usage}
    with client_for(*([penny] * 11), sent=sent) as respond:
        reason = run(respond, MODEL, "test", tmp_path, Limits(usd=0.1), lambda _: Execution("ok"))
    assert reason is StopReason.COST_LIMIT
    assert len(sent) == 10
    last = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    assert json.loads(last)["usd"] == 0.1


def test_time_limit_cuts_calls_and_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    clock = [0.0]
    monkeypatch.setattr(agent, "monotonic", lambda: clock[0])
    timeouts: list[int] = []

    def slow(script: Script):
        timeouts.append(script.seconds)
        clock[0] += 61
        return Execution("ok\n")

    with client_for({"output": [CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(minutes=1), slow) == "time_limit"
    # The model asked for the default 300 seconds; only the 60 left were granted.
    assert timeouts == [60]


class TimedEvent(BaseModel, frozen=True):
    event: str
    usd: float


@pytest.mark.parametrize("elapsed", [59, 59.5, 60, 61])
@pytest.mark.parametrize("answer", [True, False])
def test_time_left_after_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, elapsed: float, answer: bool
):
    now = 0.0
    monkeypatch.setattr(agent, "monotonic", lambda: now)
    calls: list[int] = []

    def execute(script: Script):
        nonlocal now
        calls.append(script.seconds)
        now += script.seconds
        return Execution("ok")

    with client_for({"output": [MESSAGE if answer else CALL]}) as respond:

        def delayed(request: Request):
            nonlocal now
            now = elapsed
            return respond(request)

        reason = run(delayed, MODEL, "test", tmp_path, Limits(minutes=1), execute)

    assert reason is (StopReason.COMPLETED if answer else StopReason.TIME_LIMIT)
    assert calls == ([1] if elapsed == 59 and not answer else [])
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    assert TimedEvent.model_validate_json(lines[2]) == TimedEvent(event="response", usd=0.00001345)
    assert TimedEvent.model_validate_json(lines[-1]) == TimedEvent(event="finish", usd=0.00001345)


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
    assert events[-1]["usd"] == 0


def test_other_rate_limits_are_errors(tmp_path: Path):
    with refusing_client(429, "rate_limit_exceeded", []) as respond, pytest.raises(RateLimitError):
        _ = run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call)
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(line) for line in lines]
    assert events[-1]["reason"] == "error"
    assert events[-1]["usd"] is None


class Charge(BaseModel, frozen=True):
    usd: float | None
    known_usd: float | None = None


@pytest.mark.parametrize("during_call", [True, False])
def test_interrupted_charge_after_one_settlement(tmp_path: Path, during_call: bool):
    with client_for({"output": [CALL]}) as respond:

        def interrupted(request: Request):
            if len(request.conversation) > 1:
                raise KeyboardInterrupt
            return respond(request)

        def worker(_script: Script):
            if not during_call:
                raise KeyboardInterrupt
            return Execution("ok")

        assert run(interrupted, MODEL, "test", tmp_path, Limits(), worker) is StopReason.CANCELLED
    last = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    finish = Charge.model_validate_json(last)
    if during_call:
        assert finish.usd is None
        assert finish.known_usd == 0.00001345
    else:
        assert finish.usd == 0.00001345
        assert finish.known_usd is None


def test_cancel_during_pricing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def interrupted(_pricing: Pricing, _tokens: Tokens) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(agent, "cost", interrupted)
    with client_for({"output": [MESSAGE]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) is StopReason.CANCELLED
    last = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    assert Charge.model_validate_json(last) == Charge(usd=None, known_usd=0)


def test_full_context_is_an_outcome(tmp_path: Path):
    with refusing_client(400, "context_length_exceeded", []) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call) == "context_limit"


def test_other_bad_requests_are_errors(tmp_path: Path):
    with refusing_client(400, "invalid_value", []) as respond, pytest.raises(BadRequestError):
        _ = run(respond, MODEL, "test", tmp_path, Limits(), unexpected_call)


def test_lost_interpreter_is_an_outcome(tmp_path: Path):
    def lose(_script: Script) -> Execution:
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


def test_unknown_output_items_are_recorded(tmp_path: Path):
    with client_for({"output": [MESSAGE, SEARCH]}) as respond:
        assert run(respond, MODEL, "calculate", tmp_path, Limits(), unexpected_call) is StopReason.ERROR
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(line) for line in lines]
    [reply] = [event for event in events if event["event"] == "response"]
    assert reply["unknown_output"] == ["web_search_call"]


def test_groq_null_cache_counts_are_zero(tmp_path: Path):
    usage = CHAT_USAGE | {"prompt_tokens_details": {"cached_tokens": None}}
    with chat_client_for(chat(CHAT_MESSAGE, usage=usage)) as respond:
        assert run(respond, GROQ, "calculate", tmp_path, Limits(), unexpected_call) is StopReason.COMPLETED


@pytest.mark.parametrize("details", [None, {}, {"reasoning_tokens": None}])
def test_optional_reasoning_details_do_not_affect_billing(details: object):
    usage = USAGE | {"output_tokens_details": details}
    request = Request(MODEL.name, MODEL.effort, MODEL.terms.max_output_tokens, instructions(Limits()), ())
    with client_for({"output": [MESSAGE], "usage": usage}) as respond:
        reply = respond(request)
    assert isinstance(reply.result, Answer)
    assert isinstance(reply.usage, openai.Usage)
    assert reply.usage.reasoning_tokens is None
    assert cost(MODEL.pricing, reply.usage.counts) == 13_450


def test_missing_reasoning_details_keep_the_charge():
    usage = {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}
    request = Request(MODEL.name, MODEL.effort, MODEL.terms.max_output_tokens, instructions(Limits()), ())
    with client_for({"output": [MESSAGE], "usage": usage}) as respond:
        reply = respond(request)
    assert isinstance(reply.result, Answer)
    assert isinstance(reply.usage, openai.Usage)
    assert reply.usage.reasoning_tokens is None
    assert cost(MODEL.pricing, reply.usage.counts) == 15_000


def test_bad_reasoning_count_keeps_the_charge():
    usage = USAGE | {"output_tokens_details": {"reasoning_tokens": -1}}
    request = Request(MODEL.name, MODEL.effort, MODEL.terms.max_output_tokens, instructions(Limits()), ())
    with client_for({"output": [MESSAGE], "usage": usage}) as respond:
        reply = respond(request)
    assert reply.result is Failure.ERROR
    assert reply.usage is not None
    assert cost(MODEL.pricing, reply.usage.counts) == 13_450


def test_bad_timing_keeps_the_charge():
    usage = CHAT_USAGE | {"total_time": -1}
    request = Request(GROQ.name, GROQ.effort, GROQ.terms.max_output_tokens, instructions(Limits()), ())
    with chat_client_for(chat(CHAT_MESSAGE, usage=usage)) as respond:
        reply = respond(request)
    assert reply.result is Failure.ERROR
    assert reply.usage is not None
    assert cost(GROQ.pricing, reply.usage.counts) == 21_000


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        pytest.param({"output": [CALL | {"name": "unknown"}]}, StopReason.ERROR, id="unknown-tool"),
        pytest.param({"output": [CALL, CALL | {"call_id": "second"}]}, StopReason.ERROR, id="multiple-calls"),
        pytest.param({"usage": None}, StopReason.ERROR, id="missing-usage"),
        pytest.param({"usage": INVALID_USAGE, "output": [CALL]}, StopReason.ERROR, id="impossible-cache"),
        pytest.param({"status": "failed"}, StopReason.ERROR, id="failed"),
        pytest.param({"status": "incomplete"}, StopReason.INCOMPLETE, id="incomplete"),
        pytest.param({"output": [MESSAGE, SEARCH]}, StopReason.ERROR, id="unknown-item"),
    ],
)
def test_failed_turn(tmp_path: Path, changes: dict[str, object], reason: StopReason):
    with client_for({"output": [MESSAGE]} | changes) as respond:
        assert run(respond, MODEL, "calculate", tmp_path, Limits(), unexpected_call) is reason

    assert not (tmp_path / "answer.txt").exists()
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


def test_saved_failure_reasons():
    assert {failure.name: StopReason(failure.value).value for failure in Failure} == {
        "INVALID_ARGUMENTS": "invalid_arguments",
        "REFUSAL": "refusal",
        "INCOMPLETE": "incomplete",
        "ERROR": "error",
    }
