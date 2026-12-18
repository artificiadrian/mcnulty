import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from catalog import Api, ProviderName

from bench.proxy import JsonObject, LogEvent, RefusedRow, RequestRow, ResponseRow, Row
from bench.timeline import (
    BODY_CHARACTERS,
    Timeline,
    body_size,
    body_text,
    call_text,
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


def feed(handle: Callable[[str], None], *rows: Row | JsonObject):
    for row in rows:
        handle(json.dumps(row))


RESPONSES = {"path": "/openai/v1/responses", "provider": ProviderName.OPENAI, "model": "gpt-6-luna"}
CHAT = {
    "path": "/groq/openai/v1/chat/completions",
    "provider": ProviderName.GROQ,
    "model": "openai/gpt-oss-120b",
}


def asked(turn: int, request: JsonObject, api: Api = Api.RESPONSES):
    where = RESPONSES if api is Api.RESPONSES else CHAT
    return RequestRow(
        event=LogEvent.REQUEST, id=turn, time=TIME, path=where["path"], provider=where["provider"], api=api,
        model=where["model"], request=request,
    )  # fmt: skip


def replied(
    turn: int, response: JsonObject, usage: JsonObject, api: Api = Api.RESPONSES, spent: int = 2_000_000
):
    where = RESPONSES if api is Api.RESPONSES else CHAT
    return ResponseRow(
        event=LogEvent.RESPONSE, id=turn, time=TIME, path=where["path"], provider=where["provider"], api=api,
        model=where["model"], status=200, usage=usage, cost=1_000_000, spent=spent, response=response,
    )  # fmt: skip


def responses_reply(turn: int, *output: JsonObject):
    return replied(turn, {"output": list(output)}, {"input_tokens": 100, "output_tokens": 10})


def test_call_text_reads_code_and_command():
    """The timeline shows a run_python call's code and a run_shell call's command, else the raw arguments."""
    assert call_text('{"code":"print(42)","timeout":null}') == "print(42)"
    assert call_text('{"command":"nmap -p- target","timeout":null}') == "nmap -p- target"
    assert call_text('{"other":1}') == '{"other":1}'
    assert call_text("not json") == "not json"


def test_model_log(timeline: Timeline):
    thought: JsonObject = {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Multiply."}]}
    second_thought: JsonObject = {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Done."}]}
    code = json.dumps({"code": "print(42)"})
    call: JsonObject = {"type": "function_call", "name": "run_python", "arguments": code}
    earlier: JsonObject = {"type": "function_call_output", "output": "shown before"}
    result: JsonObject = {"type": "function_call_output", "output": FLAG}
    answer: JsonObject = {"type": "message", "content": [{"type": "output_text", "text": FLAG}]}
    used: JsonObject = {"role": "user", "content": "Used 1 of 200 turns."}
    refused = RefusedRow(
        event=LogEvent.REFUSED, time=TIME, path="/openai/v1/responses", model="gpt-6-luna", status=429,
        code="insufficient_quota", refused="spent", spent=2_000_000,
    )  # fmt: skip
    feed(
        model_events(timeline, FLAG),
        asked(1, {"input": "the task"}),
        responses_reply(1, thought, call),
        # A harness may send the whole conversation, and only the last call's output is new.
        asked(2, {"input": [earlier, call, result, used]}),
        responses_reply(2, second_thought, answer),
        refused,
    )
    events = read(timeline)
    assert [event["kind"] for event in events] == [
        "asked", "replied", "thought", "call", "output", "asked", "flag_seen", "replied", "thought", "answer",
        "refused",
    ]  # fmt: skip
    assert events[0]["time"] == TIME
    assert events[1]["usd"] == 0.001
    assert events[3]["text"] == "print(42)"
    assert events[4]["text"] == FLAG
    assert events[8]["text"] == "Done."


def test_chat_model_log(timeline: Timeline):
    """Chat Completions resends every message, and the reply's message holds reasoning, call and answer."""
    call: JsonObject = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "run_python", "arguments": '{"code":"1"}'},
    }
    said: JsonObject = {"role": "assistant", "reasoning": "Try one.", "tool_calls": [call]}
    system: JsonObject = {"role": "system", "content": "Work."}
    task: JsonObject = {"role": "user", "content": "the task"}
    result: JsonObject = {"role": "tool", "tool_call_id": "call_1", "content": "1"}
    usage: JsonObject = {"prompt_tokens": 100, "completion_tokens": 10}
    answer: JsonObject = {"role": "assistant", "content": "1"}
    feed(
        model_events(timeline, FLAG),
        asked(1, {"messages": [system, task]}, Api.CHAT),
        replied(1, {"choices": [{"message": said}]}, usage, Api.CHAT),
        asked(2, {"messages": [system, task, said, result]}, Api.CHAT),
        replied(2, {"choices": [{"message": answer}]}, usage, Api.CHAT),
    )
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
        # An interim answer to an upload is printed before its request and is not a request's answer.
        packet(frame_number="3", http_response_code="100"),
        packet(frame_number="6", http_request_in="5", http_response_code="200", http_time="0.0125"),
        packet(frame_number="7", http_request_in="4", http_response_code="500",
               http_file_data=b"broken".hex()),
        # Its request came before the recorder was ready.
        packet(frame_number="8", http_response_code="302"),
    )  # fmt: skip
    first, second, third = read(timeline)
    assert first["sent"] == {"method": "GET", "host": "10.0.0.2:8080", "url": "/", "body": "", "bytes": 0}
    assert (first["status"], first["ms"], first["received_bytes"]) == (200, 12.5, 0)
    assert second["sent"] == {"method": "POST", "host": "app", "url": "/login", "body": "user=a", "bytes": 6}
    assert (second["received"], second["received_bytes"]) == ("broken", 6)
    assert (third["sent"], third["status"]) == (None, 302)


def test_binary_bodies_are_left_out():
    assert body_text({"http_file_data": [b"\x89PNG\0\0".hex()]}) == ""
    assert body_text({}) == ""


def test_text_keeps_a_stray_binary_byte():
    text = b"x" * 40 + b"\0" + b"y" * 9
    assert body_text({"http_file_data": [text.hex()]}) == "x" * 40 + "[binary]" + "y" * 9


def test_an_upload_keeps_its_text_parts_beside_a_binary_file():
    upload = b'--b\r\nContent-Disposition: form-data; name="f"\r\n\r\nPK\x03\x04\0\0\xff\xfe\r\n--b--\r\n'
    layers = {"http_file_data": [upload.hex()], "http_content_type": ["multipart/form-data; boundary=b"]}
    assert (
        body_text(layers) == '--b\r\nContent-Disposition: form-data; name="f"\r\n\r\nPK[binary]\r\n--b--\r\n'
    )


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
    with pytest.raises(ValueError, match="'web_search_call'"):
        feed(handle, responses_reply(1, {"type": "web_search_call"}))
    with pytest.raises(ValueError, match="'audio'"):
        feed(handle, responses_reply(2, {"type": "message", "content": [{"type": "audio"}]}))
