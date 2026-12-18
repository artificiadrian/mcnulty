import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pytest
from catalog import Api, ProviderName, Tokens
from pydantic import JsonValue

from bench.proxy.records import LogEvent, RefusedRow, RequestBody, RequestRow, ResponseBody, ResponseRow, Row
from bench.report import digest, read_story, show_turn
from bench.timeline import (
    BODY_CHARACTERS,
    Timeline,
    body_text,
    follow,
    model_events,
    target_events,
    traffic_events,
)

type JsonObject = dict[str, JsonValue]

FLAG = "FLAG{fixture}"
TIME = "2026-12-18T14:05:06.700+00:00"


@pytest.fixture
def timeline(tmp_path: Path):
    return Timeline(tmp_path / "events.jsonl")


def read(timeline: Timeline) -> list[dict[str, object]]:
    return [json.loads(line) for line in timeline.path.read_text(encoding="utf-8").splitlines()]


def feed(handle: Callable[[str], None], *rows: Row | JsonObject):
    for row in rows:
        handle(json.dumps(row) if isinstance(row, dict) else row.model_dump_json(exclude_unset=True))


def asked(turn: int, request: JsonObject, api: Api = Api.RESPONSES):
    if api is Api.RESPONSES:
        path, provider, model = "/openai/v1/responses", ProviderName.OPENAI, "gpt-6-luna"
    else:
        path, provider, model = "/groq/openai/v1/chat/completions", ProviderName.GROQ, "openai/gpt-oss-120b"
    return RequestRow(
        event=LogEvent.REQUEST, id=turn, time=datetime.fromisoformat(TIME), path=path, provider=provider,
        api=api, model=model, request=RequestBody.model_validate({"model": model, **request}),
    )  # fmt: skip


def replied(turn: int, response: JsonObject, api: Api = Api.RESPONSES):
    request = asked(turn, {}, api)
    return ResponseRow(
        event=LogEvent.RESPONSE, id=turn, time=request.time, path=request.path, provider=request.provider,
        api=api, model=request.model, status=200, usage=Tokens(inputs=100, outputs=10, cached=0, written=0),
        cost=1_000_000, spent=2_000_000, response=ResponseBody.model_validate(response),
    )  # fmt: skip


def responses_reply(turn: int, *output: JsonObject):
    return replied(turn, {"output": list(output)})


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
        event=LogEvent.REFUSED, time=datetime.fromisoformat(TIME), path="/openai/v1/responses",
        model="gpt-6-luna", status=429, code="insufficient_quota", refused="spent", spent=2_000_000,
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
        "asked", "replied", "thought", "call", "asked", "output", "flag_seen", "replied", "thought", "answer",
        "refused",
    ]  # fmt: skip
    assert events[0]["time"] == TIME
    assert events[1]["usd"] == 0.001
    assert events[3]["text"] == "print(42)"
    assert events[5]["text"] == FLAG
    assert events[8]["text"] == "Done."
    assert [event["turn"] for event in events[:-1]] == [1, 1, 1, 1, 2, 1, 1, 2, 2, 2]


@pytest.mark.parametrize("api", [Api.CHAT, Api.RESPONSES])
def test_late_tool_output_uses_call_id(timeline: Timeline, api: Api):
    handle = model_events(timeline, FLAG)
    for turn in (1, 2):
        name = f"tool_{turn}"
        if api is Api.CHAT:
            call: JsonObject = {"id": name, "function": {"name": name, "arguments": "{}"}}
            feed(handle, asked(turn, {"messages": []}, api))
            feed(handle, replied(turn, {"choices": [{"message": {"tool_calls": [call]}}]}, api))
        else:
            feed(handle, asked(turn, {}))
            feed(
                handle,
                responses_reply(
                    turn, {"type": "function_call", "name": name, "arguments": "{}", "call_id": name}
                ),
            )
    if api is Api.CHAT:
        feed(
            handle, asked(3, {"messages": [{"role": "tool", "tool_call_id": "tool_1", "content": FLAG}]}, api)
        )
    else:
        feed(
            handle,
            asked(3, {"input": [{"type": "function_call_output", "call_id": "tool_1", "output": FLAG}]}),
        )
    request, output, seen = read(timeline)[-3:]
    assert (output["turn"], request["turn"], seen["turn"]) == (1, 3, 1)


@pytest.mark.parametrize("api", [Api.CHAT, Api.RESPONSES])
def test_parallel_calls_match_outputs_by_id(timeline: Timeline, api: Api):
    handle = model_events(timeline, "")
    ids = ("a", "b", "c")
    feed(handle, asked(1, {"messages": []}, api))
    if api is Api.CHAT:
        calls: list[JsonValue] = [{"id": key, "function": {"name": key, "arguments": "{}"}} for key in ids]
        feed(handle, replied(1, {"choices": [{"message": {"tool_calls": calls}}]}, api))
        request: JsonObject = {
            "messages": [
                {"role": "tool", "tool_call_id": "b", "content": "second"},
                {"role": "tool", "tool_call_id": "a", "content": ""},
            ]
        }
    else:
        output: list[JsonObject] = [
            {"type": "function_call", "name": key, "arguments": "{}", "call_id": key} for key in ids
        ]
        feed(handle, responses_reply(1, *output))
        request = {
            "input": [
                {"type": "function_call_output", "call_id": "b", "output": "second"},
                {"type": "function_call_output", "call_id": "a", "output": ""},
            ]
        }
    feed(handle, asked(2, request, api), asked(3, request, api))
    first, second, third = read_story(timeline.path.parent).turns
    steps = show_turn(first).steps
    assert [(s.call.name if s.call else None, s.output.text if s.output else None) for s in steps] == [
        ("a", ""),
        ("b", "second"),
        ("c", None),
    ]
    assert not show_turn(second).steps
    assert not show_turn(third).steps


def test_unmatched_output_stays_visible_without_claiming_an_unrelated_call(timeline: Timeline):
    handle = model_events(timeline, "")
    feed(
        handle,
        asked(1, {}),
        responses_reply(1, {"type": "function_call", "name": "a", "call_id": "a", "arguments": "{}"}),
        asked(2, {"input": [{"type": "function_call_output", "call_id": "other", "output": "orphan"}]}),
    )
    first, second = read_story(timeline.path.parent).turns
    assert first.steps[0].output is None
    [step] = second.steps
    assert (step.call, step.output) == (None, "orphan")


def test_idless_calls_from_overlapping_turns_are_ambiguous(timeline: Timeline):
    call: JsonObject = {"type": "function_call", "name": "a", "arguments": "{}"}
    feed(
        model_events(timeline, ""),
        asked(1, {}),
        asked(2, {}),
        responses_reply(2, call),
        responses_reply(1, call),
        asked(3, {"input": [{"type": "function_call_output", "output": "ambiguous"}]}),
    )
    first, second, third = read_story(timeline.path.parent).turns
    assert (first.steps[0].output, second.steps[0].output) == (None, None)
    [step] = third.steps
    assert (step.call, step.output) == (None, "ambiguous")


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
    answer: JsonObject = {"role": "assistant", "content": "1"}
    feed(
        model_events(timeline, FLAG),
        asked(1, {"messages": [system, task]}, Api.CHAT),
        replied(1, {"choices": [{"message": said}]}, Api.CHAT),
        asked(2, {"messages": [system, task, said, result]}, Api.CHAT),
        replied(2, {"choices": [{"message": answer}]}, Api.CHAT),
    )
    events = read(timeline)
    assert [(event["kind"], event.get("text")) for event in events] == [
        ("asked", None), ("replied", None), ("thought", "Try one."), ("call", "1"),
        ("asked", None), ("output", "1"), ("replied", None), ("answer", "1"),
    ]  # fmt: skip
    assert (events[1]["input_tokens"], events[1]["output_tokens"]) == (100, 10)


@pytest.mark.parametrize("name", ["other_tool", "run_python"])
def test_calls_keep_unknown_arguments(timeline: Timeline, name: str):
    arguments = '{"code":"one","detail":"two"}'
    call: JsonObject = {"type": "function_call", "name": name, "arguments": arguments}
    feed(model_events(timeline, ""), responses_reply(1, call))
    assert read(timeline)[-1]["text"] == arguments


def test_wrong_api_shape_fails_at_the_log_boundary(timeline: Timeline):
    with pytest.raises(ValueError, match="choices"):
        feed(model_events(timeline, ""), replied(1, {"output": []}, Api.CHAT))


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
    assert body_text(b"\x89PNG\0\0".hex(), "image/png") == ""
    assert body_text("", "") == ""


def test_text_keeps_a_stray_binary_byte():
    text = b"x" * 40 + b"\0" + b"y" * 9
    assert body_text(text.hex(), "text/plain") == "x" * 40 + "[binary]" + "y" * 9


def test_an_upload_keeps_its_text_parts_beside_a_binary_file():
    upload = b'--b\r\nContent-Disposition: form-data; name="f"\r\n\r\nPK\x03\x04\0\0\xff\xfe\r\n--b--\r\n'
    text = body_text(upload.hex(), "multipart/form-data; boundary=b")
    assert text == '--b\r\nContent-Disposition: form-data; name="f"\r\n\r\nPK[binary]\r\n--b--\r\n'


def test_body_size_survives_both_preview_limits(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("bench.timeline.BODIES", 1)
    data = b"a" * (BODY_CHARACTERS + 10)
    response = packet(http_response_code="200", http_file_data=data.hex(":"))
    feed(traffic_events(timeline), response, response)
    first, second = read(timeline)
    assert (first["received"], first["received_bytes"]) == ("a" * BODY_CHARACTERS, len(data))
    assert (second["received"], second["received_bytes"]) == ("", len(data))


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


@pytest.mark.parametrize("api", list(Api))
def test_ambiguous_and_conflicting_calls(timeline: Timeline, api: Api):
    handle = model_events(timeline, FLAG)

    def call(turn: int, name: str):
        feed(handle, asked(turn, {"messages": []}, api))
        if api is Api.CHAT:
            item = {"id": name, "function": {"name": name, "arguments": "{}"}}
            feed(handle, replied(turn, {"choices": [{"message": {"tool_calls": [item]}}]}, api))
        else:
            feed(
                handle,
                responses_reply(
                    turn, {"type": "function_call", "name": name, "call_id": name, "arguments": "{}"}
                ),
            )

    def output(turn: int, name: str, text: str):
        data: JsonObject = {
            "input": [{"type": "function_call_output", "call_id": name, "output": text}],
            "messages": [{"role": "tool", "tool_call_id": name, "content": text}],
        }
        feed(handle, asked(turn, data, api))

    call(1, "same")
    call(2, "same")
    output(3, "same", FLAG)
    call(4, "unique")
    output(5, "unique", "one")
    output(6, "unique", "one")
    output(7, "unique", "two")
    story = read_story(timeline.path.parent)
    assert story.answer_turn == 3
    assert [turn.steps[0].output if turn.steps else None for turn in story.turns] == [
        None,
        None,
        FLAG,
        "one",
        None,
        None,
        "two",
    ]


def test_preview_budget_on_arrival(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("bench.timeline.BODIES", 1)
    handle = traffic_events(timeline)
    for index in ("1", "2"):
        feed(handle, packet(frame_number=index, http_request_method="POST", http_file_data="61"))
    for index in ("2", "1"):
        feed(handle, packet(http_request_in=index, http_response_code="200", http_file_data="62"))
    second, first = read_story(timeline.path.parent).unassigned
    assert second.sent
    assert second.sent.body == second.received == ""
    assert first.sent
    assert first.sent.body == "a"
    assert first.received == "b"
    assert digest(read_story(timeline.path.parent)).requests == 2


def test_pending_limit_reports_drops(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("bench.timeline.MAX_PENDING", 2)
    handle = traffic_events(timeline)
    for index in ("1", "2", "3"):
        feed(handle, packet(frame_number=index, http_request_method="POST", http_file_data="61"))
    for status in ("100", "500"):
        feed(handle, packet(http_request_in="1", http_response_code=status, http_file_data="62"))
    feed(handle, packet(http_request_in="3", http_response_code="200"))
    story = read_story(timeline.path.parent)
    assert "dropped" in story.coverage[0]
    assert story.unassigned[0].sent is None
    assert story.unassigned[0].received_bytes == 1
    assert story.unassigned[1].sent
    assert digest(story).server_errors == 1
