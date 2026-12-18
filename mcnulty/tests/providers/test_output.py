from pathlib import Path

import pytest
from pydantic import BaseModel

from mcnulty.agent import Limits, StopReason, run
from mcnulty.interpreter.tool import Script
from mcnulty.model import Output, Reasoning, Refusal
from tests.responses import (
    CALL,
    CHAT_CALL,
    CHAT_MESSAGE,
    CHAT_TOOL_CALL,
    CHAT_USAGE,
    GROQ,
    MESSAGE,
    MODEL,
    USAGE,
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


@pytest.mark.parametrize("groq", [False, True])
@pytest.mark.parametrize("ending", ["complete", "incomplete", "refused"])
@pytest.mark.parametrize("billing", ["priced", "missing", "invalid", "bad_details"])
def test_standalone_total(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], groq: bool, ending: str, billing: str
):
    if groq:
        finish = {"complete": "stop", "incomplete": "length", "refused": "content_filter"}[ending]
        chat_usage = {
            "priced": CHAT_USAGE,
            "missing": None,
            "invalid": CHAT_USAGE | {"prompt_tokens": -1},
            "bad_details": CHAT_USAGE | {"total_time": -1},
        }[billing]
        client = chat_client_for(chat(CHAT_MESSAGE, finish, usage=chat_usage))
    else:
        refusal = {"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}
        status = "incomplete" if ending == "incomplete" else "completed"
        usage = {
            "priced": USAGE,
            "missing": None,
            "invalid": USAGE | {"output_tokens": -1},
            "bad_details": USAGE | {"output_tokens_details": {"reasoning_tokens": -1}},
        }[billing]
        client = client_for(
            {
                "status": status,
                "usage": usage,
                "output": [refusal if ending == "refused" else MESSAGE],
            }
        )

    with client as respond:
        reason = run(respond, GROQ if groq else MODEL, "test", tmp_path, Limits(), unexpected)
    if ending == "incomplete":
        assert reason is StopReason.INCOMPLETE
    elif ending == "refused" and (groq or billing == "priced"):
        assert reason is StopReason.REFUSAL
    else:
        assert reason is (StopReason.COMPLETED if billing == "priced" else StopReason.ERROR)
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    _, _, reply, final = map(Event.model_validate_json, lines)
    if billing in {"missing", "invalid"}:
        assert reply.usd is None
        assert final.usd is None
        assert "cost unknown" in capsys.readouterr().err
    else:
        assert reply.usd == final.usd == (0.000021 if groq else 0.00001345)


@pytest.mark.parametrize(
    ("groq", "metadata"),
    [
        (False, {"service_tier": 3}),
        (True, {"system_fingerprint": ["invalid"]}),
        (True, {"x_groq": {"id": 17}}),
    ],
)
def test_invalid_optional_metadata_keeps_the_charge(tmp_path: Path, groq: bool, metadata: dict[str, object]):
    if groq:
        client = chat_client_for(chat(CHAT_MESSAGE) | metadata)
        provider, usd = GROQ, 0.000021
    else:
        client = client_for({"output": [MESSAGE]} | metadata)
        provider, usd = MODEL, 0.00001345
    with client as respond:
        assert run(respond, provider, "test", tmp_path, Limits(), unexpected) is StopReason.ERROR
    lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    _, _, reply, final = map(Event.model_validate_json, lines)
    assert reply.usd == final.usd == usd
