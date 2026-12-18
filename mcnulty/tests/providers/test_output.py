from pathlib import Path

import pytest
from pydantic import BaseModel

from mcnulty.agent import Limits, StopReason, run
from mcnulty.model import Output, Reasoning, Refusal
from mcnulty.worker import Script
from tests.responses import (
    CALL,
    CHAT_CALL,
    CHAT_TOOL_CALL,
    GROQ,
    MESSAGE,
    MODEL,
    chat,
    chat_client_for,
    client_for,
)


class Event(BaseModel, frozen=True):
    event: str
    usd: float | None = None
    unknown_output: tuple[str, ...] = ()
    output: tuple[Output, ...] = ()


def unexpected(_script: Script):
    pytest.fail("unexpected worker call")


@pytest.mark.parametrize(
    "item",
    [
        CALL | {"type": "future"},
        {"type": "future", "text": "extra"},
        {"type": "message", "content": [{"type": "future", "text": "extra"}]},
        {"type": "message", "content": [{"type": "future"}]},
        {"type": "reasoning", "summary": [{"type": "future", "text": "extra"}]},
    ],
)
def test_unknown_item_or_part_blocks_answer_and_call(tmp_path: Path, item: dict[str, object]):
    with client_for({"output": [MESSAGE, item]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected) is StopReason.ERROR
    assert not (tmp_path / "answer.txt").exists()
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    start, request, response, finish = map(Event.model_validate_json, lines)
    assert (start.event, request.event, response.event, finish.event) == (
        "start",
        "request",
        "response",
        "finish",
    )
    assert response.unknown_output == ("future",)
    assert response.usd == finish.usd == 0.00001345


def test_unknown_chat_tool_blocks_call(tmp_path: Path):
    message = CHAT_CALL | {"tool_calls": [CHAT_TOOL_CALL | {"type": "future"}]}
    with chat_client_for(chat(message, "tool_calls")) as respond:
        assert run(respond, GROQ, "test", tmp_path, Limits(), unexpected) is StopReason.ERROR
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    assert Event.model_validate_json(lines[-1]).usd == 0.000021


def test_unknown_part_keeps_known_summary_and_refusal(tmp_path: Path):
    summary = {"type": "reasoning", "summary": [{"type": "summary_text", "text": "why"}]}
    refusal = {"type": "refusal", "refusal": "no"}
    message = {"type": "message", "content": [refusal, {"type": "future"}]}
    with client_for({"output": [summary, message, CALL]}) as respond:
        assert run(respond, MODEL, "test", tmp_path, Limits(), unexpected) is StopReason.ERROR
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    reply = Event.model_validate_json(lines[-2])
    assert reply.output[:2] == (Reasoning(text="why"), Refusal(text="no"))
    assert reply.unknown_output == ("future",)
