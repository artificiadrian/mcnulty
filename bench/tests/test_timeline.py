import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from bench.timeline import (
    BODY_CHARACTERS,
    Timeline,
    body_size,
    body_text,
    follow,
    model_events,
    target_events,
    traffic_events,
)

FLAG = "FLAG{fixture}"
TIME = "2026-12-18T14:05:06.700+00:00"


@pytest.fixture
def timeline(tmp_path: Path):
    return Timeline(tmp_path / "events.jsonl")


def read(timeline: Timeline) -> list[dict[str, object]]:
    return [json.loads(line) for line in timeline.path.read_text(encoding="utf-8").splitlines()]


def feed(handle: Callable[[str], None], *rows: dict[str, object]):
    for row in rows:
        handle(json.dumps(row))


def asked(turn: int, sent: object) -> dict[str, object]:
    request = {"input": sent}
    return {"event": "request", "id": turn, "time": TIME, "path": "/openai/v1/responses", "api": "responses",
            "request": request}  # fmt: skip


def replied(turn: int, *output: dict[str, object]):
    usage = {"input_tokens": 100, "output_tokens": 10}
    return {"event": "response", "id": turn, "time": TIME, "path": "/openai/v1/responses", "api": "responses",
            "status": 200, "usage": usage, "cost": 1_000_000, "spent": 2_000_000, "response": {
                "output": output}}  # fmt: skip


def test_model_log(timeline: Timeline):
    thought = {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Multiply."}]}
    second_thought = {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Done."}]}
    code = json.dumps({"code": "print(42)"})
    call: dict[str, object] = {"type": "function_call", "name": "run_python", "arguments": code}
    earlier = {"type": "function_call_output", "output": "shown before"}
    result = {"type": "function_call_output", "output": FLAG}
    answer = {"type": "message", "content": [{"type": "output_text", "text": FLAG}]}
    feed(
        model_events(timeline, FLAG),
        asked(1, "the task"),
        replied(1, thought, call),
        # A harness may send the whole conversation, and only the last call's output is new.
        asked(2, [earlier, call, result, {"role": "user", "content": "Used 1 of 200 turns."}]),
        replied(2, second_thought, answer),
        {
            "event": "refused",
            "time": TIME,
            "path": "/openai/v1/responses",
            "status": 429,
            "code": "insufficient_quota",
            "refused": "spent",
        },
    )
    events = read(timeline)
    assert [(event["source"], event["kind"]) for event in events] == [
        ("model", "asked"), ("model", "replied"), ("model", "thought"), ("code", "call"),
        ("code", "output"), ("model", "asked"), ("bench", "flag_seen"),
        ("model", "replied"), ("model", "thought"), ("model", "answer"), ("model", "refused"),
    ]  # fmt: skip
    assert events[0]["time"] == TIME
    assert events[1]["usd"] == 0.001
    assert events[3]["text"] == "print(42)"
    assert events[4]["text"] == FLAG
    assert events[8]["text"] == "Done."


def test_chat_model_log(timeline: Timeline):
    """Chat Completions resends every message, and the reply's message holds reasoning, call and answer."""
    call = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "run_python", "arguments": '{"code":"1"}'},
    }
    said = {"role": "assistant", "reasoning": "Try one.", "tool_calls": [call]}
    task = [{"role": "system", "content": "Work."}, {"role": "user", "content": "the task"}]
    result = {"role": "tool", "tool_call_id": "call_1", "content": "1"}
    usage = {"prompt_tokens": 100, "completion_tokens": 10}
    feed(
        model_events(timeline, FLAG),
        {"event": "request", "id": 1, "time": TIME, "api": "chat",
         "request": {"messages": task}},
        {"event": "response", "id": 1, "time": TIME, "api": "chat", "status": 200, "usage": usage,
         "cost": 1, "spent": 1, "response": {"choices": [{"message": said}]}},
        {"event": "request", "id": 2, "time": TIME, "api": "chat",
         "request": {"messages": [*task, said, result]}},
        {"event": "response", "id": 2, "time": TIME, "api": "chat", "status": 200, "usage": usage, "cost": 1,
         "spent": 2, "response": {"choices": [{"message": {"role": "assistant", "content": "1"}}]}},
    )  # fmt: skip
    events = read(timeline)
    assert [(event["kind"], event.get("text")) for event in events] == [
        ("asked", None), ("replied", None), ("thought", "Try one."), ("call", "1"),
        ("output", "1"), ("asked", None), ("replied", None), ("answer", "1"),
    ]  # fmt: skip
    assert (events[1]["input_tokens"], events[1]["output_tokens"]) == (100, 10)


def packet(**layers: str):
    return {"timestamp": "1797602763026", "layers": {name: [value] for name, value in layers.items()}}


def test_traffic_pairs_requests_with_answers(timeline: Timeline):
    feed(
        traffic_events(timeline),
        {"index": {"_index": "packets"}},
        packet(frame_number="4", http_request_method="POST", http_host="app", http_request_uri="/login",
               http_file_data=b"user=a".hex()),
        packet(frame_number="5", ip_dst="10.0.0.2", tcp_dstport="8080", http_request_method="GET",
               http_request_uri="/"),
        packet(frame_number="6", http_request_in="5", http_response_code="200", http_time="0.0125"),
        packet(frame_number="7", http_request_in="4", http_response_code="500",
               http_file_data=b"broken".hex()),
        # Its request came before the recorder was ready.
        packet(frame_number="8", http_response_code="302"),
    )  # fmt: skip
    first, second, third = read(timeline)
    assert (first["method"], first["host"], first["url"]) == ("GET", "10.0.0.2:8080", "/")
    assert (first["status"], first["ms"]) == (200, 12.5)
    assert (second["url"], second["sent"], second["received"]) == ("/login", "user=a", "broken")
    assert (second["sent_bytes"], second["received_bytes"], first["received_bytes"]) == (6, 6, 0)
    assert third["status"] == 302


def test_binary_bodies_are_left_out():
    assert body_text({"http_file_data": [b"\x89PNG\0\0".hex()]}) == ""
    assert body_text({}) == ""


def test_a_long_body_keeps_its_start_and_its_size():
    layers = {"http_file_data": [":".join(f"{byte:02x}" for byte in b"a" * (BODY_CHARACTERS + 10))]}
    assert (len(body_text(layers)), body_size(layers)) == (BODY_CHARACTERS, BODY_CHARACTERS + 10)


def docker_event(action: str, **attributes: str):
    attributes["com.docker.compose.service"] = "web"
    return {"Action": action, "Actor": {"Attributes": attributes}, "timeNano": 1_797_602_763_000_000_000}


def test_target_incidents(timeline: Timeline):
    incidents: list[str] = []
    feed(
        target_events(timeline, incidents),
        docker_event("die", exitCode="137"),
        docker_event("start"),
        docker_event("health_status: healthy"),
        docker_event("health_status: unhealthy"),
    )
    assert incidents == ["web stopped with exit code 137", "web is unhealthy"]
    assert [event["bad"] for event in read(timeline)] == [True, False, False, True]


def test_follow_keeps_the_raw_log_and_survives_bad_lines(tmp_path: Path):
    handled: list[str] = []

    def handle(line: str):
        if line == "bad\n":
            raise ValueError
        handled.append(line)

    copy = tmp_path / "raw.log"
    command = [sys.executable, "-uc", "print('one'); print('bad'); print('two'); input()"]
    with follow(command, handle, copy):
        while len(handled) < 2:
            pass
    assert handled == ["one\n", "two\n"]
    assert copy.read_text(encoding="utf-8") == "one\nbad\ntwo\n"


def test_unknown_reply_items_fail(timeline: Timeline):
    handle = model_events(timeline, FLAG)
    with pytest.raises(ValueError, match="unknown Responses output item 'web_search_call'"):
        feed(handle, replied(1, {"type": "web_search_call"}))
    with pytest.raises(ValueError, match="unknown Responses message part 'audio'"):
        feed(handle, replied(2, {"type": "message", "content": [{"type": "audio"}]}))
