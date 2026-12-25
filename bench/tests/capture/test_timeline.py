import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import WriteOutput
from mcnulty.providers.base import Api, ProviderName, Tokens
from pydantic import JsonValue
from tasks import SETUP, planned, task

from bench.analysis.digest import digest
from bench.analysis.timelines import read_story
from bench.capture.events import Asked, now
from bench.capture.model_events import ModelStream
from bench.capture.timeline import Timeline, follow, target_events
from bench.capture.traffic import BODY_CHARACTERS, HEADER_CHARACTERS, body_text, traffic_events
from bench.dashboard.turns import show_turn
from bench.proxy.records import (
    ROW,
    LogEvent,
    ModelKey,
    ModelName,
    ProxyPath,
    RefusalCode,
    RefusedRow,
    RequestBody,
    RequestRow,
    ResponseBody,
    ResponseRow,
    Row,
)
from bench.saved.attempts import read_result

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
        path, provider, model = (
            "/deepinfra/v1/openai/chat/completions",
            ProviderName.DEEPINFRA,
            "openai/gpt-oss-120b",
        )
    return RequestRow(
        event=LogEvent.REQUEST, id=turn, time=datetime.fromisoformat(TIME),
        key=ModelKey(provider=provider, api=api, path=ProxyPath(path), model=ModelName(model)),
        request=RequestBody.model_validate({"model": model, **request}),
    )  # fmt: skip


def replied(turn: int, response: JsonObject, api: Api = Api.RESPONSES):
    request = asked(turn, {}, api)
    return ResponseRow(
        event=LogEvent.RESPONSE, id=turn, time=request.time, key=request.key, status=200,
        usage=Tokens(inputs=100, outputs=10, cached=0, written=0),
        cost=1_000_000, spent=2_000_000, response=ResponseBody.model_validate(response),
    )  # fmt: skip


def responses_reply(turn: int, *output: JsonObject):
    return replied(turn, {"output": list(output)})


def test_model_log(timeline: Timeline):
    thought: JsonObject = {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Multiply."}]}
    second_thought: JsonObject = {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Done."}]}
    code = json.dumps({"code": "print(42)"})
    call: JsonObject = {"type": "function_call", "name": "run", "arguments": code}
    earlier: JsonObject = {"type": "function_call_output", "output": "shown before"}
    result: JsonObject = {"type": "function_call_output", "output": FLAG}
    answer: JsonObject = {"type": "message", "content": [{"type": "output_text", "text": FLAG}]}
    used: JsonObject = {"role": "user", "content": "Used 1 of 200 turns."}
    refused = RefusedRow(
        event=LogEvent.REFUSED, time=datetime.fromisoformat(TIME), path=ProxyPath("/openai/v1/responses"),
        model="gpt-6-luna", status=429, code=RefusalCode.BUDGET, refused="spent", spent=2_000_000,
    )  # fmt: skip
    feed(
        ModelStream(timeline, FLAG),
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
    assert (events[3]["text"], events[3]["language"]) == ("print(42)", "python")
    assert events[0]["time"] == TIME
    assert events[1]["usd"] == 0.001
    assert events[3]["text"] == "print(42)"
    assert events[5]["text"] == FLAG
    assert events[8]["text"] == "Done."
    assert [event["turn"] for event in events[:-1]] == [1, 1, 1, 1, 2, 1, 1, 2, 2, 2]


@pytest.mark.parametrize("api", [Api.CHAT, Api.RESPONSES])
def test_late_tool_output_uses_call_id(timeline: Timeline, api: Api):
    handle = ModelStream(timeline, FLAG)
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
    handle = ModelStream(timeline, "")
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
    handle = ModelStream(timeline, "")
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
        ModelStream(timeline, ""),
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
        "function": {"name": "run", "arguments": '{"code":"1"}'},
    }
    said: JsonObject = {"role": "assistant", "reasoning_content": "Try one.", "tool_calls": [call]}
    system: JsonObject = {"role": "system", "content": "Work."}
    task: JsonObject = {"role": "user", "content": "the task"}
    result: JsonObject = {"role": "tool", "tool_call_id": "call_1", "content": "1"}
    answer: JsonObject = {"role": "assistant", "content": "1"}
    feed(
        ModelStream(timeline, FLAG),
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
    assert events[3]["language"] == "python"


@pytest.mark.parametrize("name", ["other_tool", "run", "run_python"])
def test_calls_keep_unknown_arguments(timeline: Timeline, name: str):
    arguments = '{"code":"one","detail":"two"}'
    call: JsonObject = {"type": "function_call", "name": name, "arguments": arguments}
    feed(ModelStream(timeline, ""), responses_reply(1, call))
    last = read(timeline)[-1]
    assert (last["text"], last["language"]) == (arguments, None)


def test_wrong_api_shape_fails_at_the_log_boundary(timeline: Timeline):
    feed(ModelStream(timeline, ""), replied(1, {"output": []}, Api.CHAT))
    assert [row["kind"] for row in read(timeline)] == ["replied", "loss"]


def packet(**layers: str) -> JsonObject:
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
    assert first["sent"] == {
        "method": "GET", "host": "10.0.0.2:8080", "url": "/", "body": "", "omitted": None, "bytes": 0,
    }  # fmt: skip
    assert first["received_omitted"] is None
    assert (first["status"], first["ms"], first["received_bytes"]) == (200, 12.5, 0)
    assert second["sent"] == {
        "method": "POST", "host": "app", "url": "/login", "body": "user=a", "omitted": None, "bytes": 6,
    }  # fmt: skip
    assert (second["received"], second["received_bytes"]) == ("broken", 6)
    assert (third["sent"], third["status"]) == (None, 302)


def test_long_addresses_are_cut(timeline: Timeline):
    long = "x" * (HEADER_CHARACTERS + 1)
    feed(
        traffic_events(timeline),
        packet(frame_number="1", http_request_method="GET", http_host=long, http_request_uri=long),
        packet(frame_number="2", http_request_in="1", http_response_code="200", http_content_type=long),
    )
    [event] = read(timeline)
    assert long not in str(event)
    assert str(event).count(long[1:]) == 3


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


def test_body_size_survives_both_limits(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("bench.capture.traffic.BODY_BUDGET", BODY_CHARACTERS)
    data = b"a" * (BODY_CHARACTERS + 10)
    response = packet(http_response_code="200", http_file_data=data.hex(":"))
    feed(traffic_events(timeline), response, response)
    first, second = read(timeline)
    assert (first["received"], first["received_bytes"]) == ("a" * BODY_CHARACTERS, len(data))
    assert (second["received"], second["received_bytes"]) == ("", len(data))
    assert (first["received_omitted"], second["received_omitted"]) == (None, "limit")


def test_a_scan_does_not_cost_a_later_post_its_body(timeline: Timeline):
    handle = traffic_events(timeline)
    page = packet(http_response_code="404", http_file_data=(b"x" * 207).hex())
    feed(handle, *[page] * 3000)
    feed(
        handle,
        packet(frame_number="1", http_request_method="POST", http_file_data=b"{}".hex()),
        packet(http_request_in="1", http_response_code="200", http_file_data=b"[1]".hex()),
        packet(http_response_code="200", http_file_data=b"\x89PNG\0\0".hex(), http_content_type="image/png"),
    )
    post, image = read(timeline)[-2:]
    assert isinstance(post["sent"], dict)
    assert (post["sent"]["body"], post["received"]) == ("{}", "[1]")
    assert (image["received"], image["received_omitted"]) == ("", "binary")


def docker_event(action: str, **attributes: str) -> JsonObject:
    values: JsonObject = {**attributes, "com.docker.compose.service": "web"}
    return {"Action": action, "Actor": {"Attributes": values}, "timeNano": 1_797_602_763_000_000_000}


def test_target_incidents(timeline: Timeline):
    feed(
        target_events(timeline),
        docker_event("die", exitCode="137"),
        docker_event("start"),
        docker_event("health_status: healthy"),
        docker_event("health_status: unhealthy"),
    )
    assert timeline.first_incident == "web stopped with exit code 137"
    changes = read(timeline)
    assert [event["bad"] for event in changes] == [True, False, False, True]
    assert [event["text"] for event in changes] == [
        "stopped with exit code 137",
        "started",
        "is healthy",
        "is unhealthy",
    ]


def test_first_incident_survives_failed_append(timeline: Timeline):
    from concurrent.futures import ThreadPoolExecutor

    timeline.path.mkdir()
    handle = target_events(timeline)
    feed(handle, docker_event("start"))
    assert timeline.first_incident is None
    feed(handle, docker_event("oom"), docker_event("health_status: unhealthy"))
    assert timeline.first_incident == "web ran out of memory"
    with ThreadPoolExecutor(max_workers=4) as writers:
        _ = list(writers.map(handle, [json.dumps(docker_event("start"))] * 8))
    timeline.path.rmdir()
    feed(handle, docker_event("start"))
    assert timeline.coverage == ("events.jsonl append failed",)
    assert timeline.first_incident == "web ran out of memory"
    assert [event["text"] for event in read(timeline)] == ["started"]


def test_follow_keeps_the_raw_log_and_survives_bad_lines(tmp_path: Path):
    handled: list[str] = []

    def handle(line: str):
        if line == "bad\n":
            raise ValueError
        handled.append(line)

    copy = tmp_path / "raw.log"
    command = [sys.executable, "-uc", "print('one'); print('bad'); print('two'); input()"]
    with follow("test", command, handle, Timeline(tmp_path / "events.jsonl"), copy):
        while len(handled) < 2:
            pass
    assert handled == ["one\n", "two\n"]
    assert copy.read_text(encoding="utf-8") == "one\nbad\ntwo\n"


def test_unsupported_detail_still_records_first_observation(timeline: Timeline):
    handle = ModelStream(timeline, FLAG)
    feed(
        handle, asked(1, {}), responses_reply(1, {"type": "future", "text": FLAG}), asked(2, {"input": FLAG})
    )
    asked_event, _, loss, seen, _ = read(timeline)
    assert (asked_event["provider"], asked_event["model"]) == ("openai", "gpt-6-luna")
    assert loss["kind"] == "loss"
    assert seen == dict(kind="flag_seen", turn=1, time=TIME, source="response", spent=0.002, uncertain=False)


def test_refusal_observation_has_no_turn(timeline: Timeline):
    feed(
        ModelStream(timeline, FLAG),
        RefusedRow(
            event=LogEvent.REFUSED,
            time=datetime.fromisoformat(TIME),
            path=ProxyPath("/openai/v1/responses"),
            model="fixture",
            status=429,
            code=RefusalCode.BUDGET,
            refused=FLAG,
            spent=0,
        ),
    )
    _, seen = read(timeline)
    assert seen["source"] == "refusal"
    assert seen["turn"] is None
    assert seen["spent"] == 0


@pytest.mark.parametrize("cut", range(6))
@pytest.mark.parametrize("charge", [None, 0])
def test_observation_after_reverse_settlements(timeline: Timeline, cut: int, charge: int | None):
    failed = responses_reply(2).model_copy(update={"cost": charge, "status": 502, "usage": None, "spent": 0})
    priced = responses_reply(1).model_copy(update={"spent": 1_000_000})
    rows = (asked(1, {}), asked(2, {}), failed, priced, asked(3, {"input": FLAG}))
    stream = ModelStream(timeline, FLAG)
    feed(stream, *rows[:cut])
    stream.complete(rows)
    _, _, failure, _, _, seen = read(timeline)
    assert failure["usd"] == charge
    assert (seen["spent"], seen["uncertain"]) == (0.001, charge is None)
    assert (seen["source"], seen["turn"]) == ("request", 3)


def test_simultaneous_outputs_have_no_unique_origin(timeline: Timeline):
    stream = ModelStream(timeline, FLAG)
    outputs: list[JsonValue] = []
    for turn in (1, 2):
        call: JsonObject = {"type": "function_call", "name": "tool", "arguments": "{}", "call_id": str(turn)}
        feed(stream, asked(turn, {}), responses_reply(turn, call))
        outputs.append({"type": "function_call_output", "call_id": str(turn), "output": FLAG})
    feed(stream, asked(3, {"input": outputs}))
    seen = read(timeline)[-1]
    assert seen["source"] == "output"
    assert seen["turn"] is None


def test_unknown_reply_items_fail(timeline: Timeline):
    handle = ModelStream(timeline, FLAG)
    feed(handle, responses_reply(1, {"type": "web_search_call"}))
    feed(handle, responses_reply(2, {"type": "message", "content": [{"type": "audio"}]}))
    feed(handle, responses_reply(3, {"type": "reasoning", "summary": [{"type": "bad", "text": "x"}]}))
    call: JsonObject = {"type": "bad", "function": {"name": "a", "arguments": "{}"}}
    feed(handle, replied(4, {"choices": [{"message": {"tool_calls": [call]}}]}, Api.CHAT))
    feed(handle, asked(5, {"messages": "PRIVATE_DETAIL"}, Api.CHAT))
    valid: JsonObject = {"type": "output_text", "text": "known"}
    feed(handle, responses_reply(5, {"type": "message", "content": [valid, {"type": "future"}]}))
    rows = read(timeline)
    assert [row["kind"] for row in rows] == ["replied", "loss"] * 4 + ["asked", "loss", "replied", "loss"]
    assert "PRIVATE_DETAIL" not in str(rows)


@pytest.mark.parametrize("api", list(Api))
def test_ambiguous_and_conflicting_calls(timeline: Timeline, api: Api):
    handle = ModelStream(timeline, FLAG)

    def call(turn: int, name: str):
        feed(handle, asked(turn, {"messages": []}, api))
        if api is Api.CHAT:
            item: JsonObject = {"id": name, "function": {"name": name, "arguments": "{}"}}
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
    assert story.observation
    assert story.observation.turn is None
    assert [turn.steps[0].output if turn.steps else None for turn in story.turns] == [
        None,
        None,
        FLAG,
        "one",
        None,
        None,
        "two",
    ]


def test_ambiguous_outputs_consume_anonymous_call(timeline: Timeline):
    call: JsonObject = {"type": "function_call", "name": "tool", "arguments": "{}"}
    output: JsonObject = {"type": "function_call_output", "output": "unknown"}
    feed(
        ModelStream(timeline, FLAG),
        asked(1, {}),
        responses_reply(1, call),
        asked(2, {"input": [output, output]}),
        asked(3, {"input": [output | {"output": FLAG}]}),
    )
    story = read_story(timeline.path.parent)
    assert story.observation
    assert story.observation.turn is None
    assert [len(turn.steps) for turn in story.turns] == [1, 2, 1]
    assert story.turns[0].steps[0].output is None


def test_body_budget_is_spent_on_arrival(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("bench.capture.traffic.BODY_BUDGET", 3)
    handle = traffic_events(timeline)
    for index in ("1", "2"):
        feed(handle, packet(frame_number=index, http_request_method="POST", http_file_data="61"))
    for index in ("2", "1"):
        feed(handle, packet(http_request_in=index, http_response_code="200", http_file_data="62"))
    assert digest(read_story(timeline.path.parent)).requests == 2
    timeline.add(Asked(time=now(), turn=1))
    second, first = read_story(timeline.path.parent).turns[0].requests
    assert first.sent
    assert second.sent
    assert (first.sent.body, second.sent.body, second.received) == ("a", "a", "b")
    assert (first.received, first.received_omitted) == ("", "limit")
    assert digest(read_story(timeline.path.parent)).requests == 2


def test_pending_limit_reports_drops(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("bench.capture.traffic.MAX_PENDING", 2)
    handle = traffic_events(timeline)
    for index in ("1", "2", "3"):
        feed(handle, packet(frame_number=index, http_request_method="POST", http_file_data="61"))
    for status in ("100", "500"):
        feed(handle, packet(http_request_in="1", http_response_code=status, http_file_data="62"))
    feed(handle, packet(http_request_in="3", http_response_code="200"))
    story = read_story(timeline.path.parent)
    assert "dropped" in story.coverage[0]
    assert digest(story).server_errors == 1
    timeline.add(Asked(time=now(), turn=1))
    first, second = read_story(timeline.path.parent).turns[0].requests
    assert first.sent is None
    assert first.received_bytes == 1
    assert second.sent


def test_responses_without_a_status_are_reported_once(timeline: Timeline):
    handle = traffic_events(timeline)
    feed(
        handle,
        packet(frame_number="1", http_request_method="GET"),
        packet(http_request_in="1"),
        packet(http_response_code=""),
        packet(http_response_code="200"),
    )
    loss, answered = read(timeline)
    assert "without a status code" in str(loss["text"])
    assert answered["status"] == 200


def test_an_unreadable_line_names_its_source_and_keeps_its_text_private(timeline: Timeline):
    from threading import Event

    arrived = Event()
    handle = traffic_events(timeline)

    def signalled(line: str):
        arrived.set()
        handle(line)

    command = [sys.executable, "-uc", "print('PRIVATE_DETAIL'); import time; time.sleep(10)"]
    with follow("traffic recorder", command, signalled, timeline):
        assert arrived.wait(3)
    text = str(read(timeline)[0]["text"])
    assert text == "traffic recorder line 1 unreadable (ValidationError)"


@pytest.mark.parametrize("cut", [0, 1, 2, 3])
def test_final_suffix(timeline: Timeline, cut: int):
    from bench.execution import evidence

    lines = [
        asked(1, {}).model_dump_json() + "\n",
        responses_reply(1, {"type": "future", "text": "PRIVATE_DETAIL"})
        .model_copy(update={"spent": 1_000_000})
        .model_dump_json()
        + "\n",
    ]
    data = "".join(lines)
    run_dir = timeline.path.parent
    final = run_dir / "model.final.jsonl"
    _ = final.write_text(data, encoding="utf-8")
    live = data[: [0, len(lines[0]), len(lines[0]) + 5, len(data)][cut]]
    _ = (run_dir / "model.jsonl").write_text(live, encoding="utf-8")
    model = ModelStream(timeline, "")
    for line in live.splitlines(keepends=True):
        if line.endswith("\n"):
            model(line)
    assert evidence.save_proxy_log(final, run_dir / "model.jsonl", model).usd == 0.001
    rows = read(timeline)
    assert [row["kind"] for row in rows] == ["asked", "replied", "loss"]
    assert "model.jsonl line 2" in str(rows[-1]["text"])
    assert "PRIVATE_DETAIL" not in str(rows)


@pytest.mark.parametrize("cut", range(5))
def test_uncertain_log_replays_only_after_validation(tmp_path: Path, cut: int):
    from bench.execution import evidence

    model = ModelStream(Timeline(tmp_path / "events.jsonl"), FLAG)
    failed = responses_reply(2).model_copy(update={"cost": None, "status": 502, "usage": None, "spent": 0})
    priced = replied(1, {"output": [], "extra": FLAG}).model_copy(update={"spent": 1_000_000})
    rows = [asked(1, {}), asked(2, {}), failed, priced]
    feed(model, *rows[:cut])
    data = "".join(row.model_dump_json() + "\n" for row in rows)
    final = tmp_path / "model.final.jsonl"
    _ = final.write_text(data + "invalid\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="validate spending"):
        _ = evidence.save_proxy_log(final, tmp_path / "model.jsonl", model)
    assert model.lines == cut
    _ = final.write_text(data, encoding="utf-8")
    with pytest.raises(RuntimeError, match="unknown cost"):
        _ = evidence.save_proxy_log(final, tmp_path / "model.jsonl", model)
    assert final.exists()
    _, _, failure, _, seen = read(model.timeline)
    assert failure["usd"] is None
    assert (seen["source"], seen["spent"], seen["uncertain"]) == ("response", 0.001, True)


def test_output_across_live_and_final_records(tmp_path: Path):
    from bench.proxy.ledger import ledger

    call: JsonObject = {"type": "function_call", "name": "tool", "arguments": "{}", "call_id": "id"}
    output: JsonObject = {"type": "function_call_output", "call_id": "id", "output": FLAG}
    rows = [
        asked(1, {}),
        responses_reply(1, call).model_copy(update={"spent": 1_000_000}),
        asked(2, {"input": [output]}),
        responses_reply(2),
    ]
    lines = [row.model_dump_json() for row in rows]
    live = ModelStream(Timeline(tmp_path / "live"), FLAG)
    split = ModelStream(Timeline(tmp_path / "split"), FLAG)
    for line in lines:
        live(line)
    for line in lines[:2]:
        split(line)
    split.complete(map(ROW.validate_json, lines))
    assert ledger(lines).usd == 0.002
    assert split.lines == live.lines == 4
    assert read(split.timeline) == read(live.timeline)
    _, _, _, _, result, seen, _ = read(split.timeline)
    assert (result["turn"], result["call_index"], seen["turn"]) == (1, 0, 1)


def test_lost_append_keeps_grade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_output: WriteOutput):
    import subprocess
    from contextlib import nullcontext

    from bench.execution import runner
    from bench.saved.batches import Batch
    from bench.verdicts import Status

    def command(args: list[str], **kwargs: object):
        if args[1] == "cp" and args[2].endswith(":/out"):
            write_output(kwargs["stdout"], {"workspace/report.md": "42"})
        return subprocess.CompletedProcess(args, 0, stdout="0" if args[1] == "wait" else "")

    monkeypatch.setattr(subprocess, "run", command)
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    (tmp_path / "events.jsonl").mkdir()
    result = runner.run_task(
        task("arithmetic", "product"),
        planned(task("arithmetic", "product")),
        SETUP,
        batch=Batch("fixture", (), 1, 1, 1),
        run_dir=tmp_path,
    )
    assert result.status == Status.PASS
    assert result.evidence.coverage == ("events.jsonl append failed",)
    assert read_result((tmp_path / "result.json").read_bytes()) == result


def test_observer_loss_is_bounded(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    from threading import Event

    monkeypatch.setattr("bench.capture.timeline.FOLLOW_SECONDS", 0.1)
    release, started = Event(), Event()

    def stalled(_line: str):
        started.set()
        _ = release.wait(5)

    command = [sys.executable, "-uc", "print('private'); import time; time.sleep(10)"]
    try:
        with follow("test", command, stalled, timeline, timeline.path.parent):
            assert started.wait(3)
        issues = read_story(timeline.path.parent).coverage
        assert any("copy failed" in issue for issue in issues)
        assert any("stalled" in issue for issue in issues)
    finally:
        release.set()


def test_early_observer_exit(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    import subprocess

    launch = subprocess.Popen[str]
    launched: list[subprocess.Popen[str]] = []

    def recorded(command: list[str], **options: Any):
        launched.append(launch(command, **options))
        return launched[0]

    monkeypatch.setattr("bench.capture.timeline.subprocess.Popen", recorded)
    with follow("test", [sys.executable, "-c", "raise SystemExit(1)"], lambda _line: None, timeline):
        assert launched[0].wait(3) == 1
    assert "exited early" in read_story(timeline.path.parent).coverage[0]


@pytest.mark.parametrize("interrupt", [True, False])
def test_stalled_reader_cannot_change_final_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupt: bool
):
    from contextlib import nullcontext
    from threading import Event, Thread, current_thread

    from bench.execution import evidence

    monkeypatch.setattr("bench.capture.timeline.FOLLOW_SECONDS", 0.1)
    timeline = Timeline(tmp_path / "events.jsonl")
    model = ModelStream(timeline, "")
    paused, resume = Event(), Event()
    readers: list[Thread] = []
    reply = responses_reply(1).model_copy(update={"spent": 1_000_000})
    data = asked(1, {}).model_dump_json() + "\n" + reply.model_dump_json() + "\n"
    final = tmp_path / "model.final.jsonl"
    _ = final.write_text(data, encoding="utf-8")
    live = tmp_path / "model.jsonl"

    def delayed(line: str):
        readers.append(current_thread())
        paused.set()
        assert resume.wait(5)
        model(line)

    try:
        command = [sys.executable, "-uc", f"print({data!r}, end='')"]
        with (
            pytest.raises(KeyboardInterrupt) if interrupt else nullcontext(),
            follow("test", command, delayed, timeline, live),
        ):
            assert paused.wait(3)
            if interrupt:

                def interrupted(_timeout: float):
                    raise KeyboardInterrupt

                monkeypatch.setattr(readers[0], "join", interrupted)
        assert evidence.save_proxy_log(final, tmp_path / "model.jsonl", model).usd == 0.001
        published = read(timeline)
    finally:
        resume.set()
        Thread.join(readers[0], 3)
    assert not readers[0].is_alive()
    assert live.read_text(encoding="utf-8") == data
    assert model.lines == 2
    assert read(timeline) == published
    assert [row["kind"] for row in published] == ["loss", "asked", "replied"]


def test_copy_only_does_not_wait_for_newline(tmp_path: Path):
    from time import monotonic, sleep

    copy = tmp_path / "copy"
    size = 262144
    command = [sys.executable, "-uc", f"import sys, time; sys.stdout.write('x' * {size}); time.sleep(5)"]
    with follow("test", command, None, Timeline(tmp_path / "events.jsonl"), copy):
        deadline = monotonic() + 3
        while not copy.exists() or copy.stat().st_size < size:
            assert monotonic() < deadline
            sleep(0.01)
    assert copy.read_bytes() == b"x" * size


@pytest.mark.parametrize("cut", [1, 2, 3])
def test_retired_projection_reconstructs_prefix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: int):
    from threading import Event, Thread, current_thread

    from bench.capture.model_events import Projection
    from bench.execution import evidence

    live = tmp_path / "model.jsonl"
    final = tmp_path / "model.final.jsonl"
    call: JsonObject = {"type": "function_call", "name": "tool", "arguments": "{}", "call_id": "id"}
    output: JsonObject = {"type": "function_call_output", "call_id": "id", "output": FLAG}
    rows = (
        asked(1, {}),
        responses_reply(1, call).model_copy(update={"spent": 1_000_000}),
        asked(2, {"input": [output]}),
        responses_reply(2),
    )
    data = "".join(row.model_dump_json() + "\n" for row in rows)
    _ = final.write_text(data, encoding="utf-8")
    timeline = Timeline(tmp_path / "events.jsonl")
    model = ModelStream(timeline, FLAG)
    monkeypatch.setattr("bench.capture.timeline.FOLLOW_SECONDS", 0.1)
    paused, resume = Event(), Event()
    readers: list[Thread] = []
    original = Projection.events

    def delayed(self: Projection, row: Row, number: int):
        events = original(self, row, number)
        if number == cut and not readers:
            readers.append(current_thread())
            paused.set()
            assert resume.wait(5)
        return events

    monkeypatch.setattr(Projection, "events", delayed)
    try:
        with follow("test", [sys.executable, "-uc", f"print({data!r}, end='')"], model, timeline, live):
            assert paused.wait(3)
        assert model.lines == cut - 1
        assert evidence.save_proxy_log(final, tmp_path / "model.jsonl", model).usd == 0.002
        published = read(timeline)
    finally:
        resume.set()
        readers[0].join(3)
    assert model.lines == 4
    assert read(timeline) == published
    assert [row["kind"] for row in published if row["kind"] != "loss"] == [
        "asked",
        "replied",
        "call",
        "asked",
        "output",
        "flag_seen",
        "replied",
    ]
    assert published[-2]["turn"] == 1
    assert live.read_text(encoding="utf-8") == data


def test_replay_retains_fixed_size_output_identities():
    from bench.capture.model_events import Projection

    parser = Projection(FLAG)
    call_id = "long" * 32000
    call: JsonObject = {"type": "function_call", "name": "tool", "arguments": "{}", "call_id": call_id}
    output: JsonObject = {"type": "function_call_output", "call_id": call_id, "output": FLAG}
    _ = parser.events(responses_reply(1, call), 1)
    [_, result, _] = parser.events(asked(2, {"input": [output]}), 2)
    from bench.capture.events import Output

    assert isinstance(result, Output)
    assert result.call_id == call_id
    assert all(key is not None and len(key) == 32 for _, key in parser.calls)
    assert all(len(key) == len(body) == 32 for _, key, body in parser.seen)


def test_chat_alternative_positions(timeline: Timeline):
    choices: list[JsonValue] = [{"message": {"content": text}} for text in ("one", "")]
    feed(ModelStream(timeline, ""), replied(1, {"choices": choices}, Api.CHAT))
    assert [(row["choice"], row["text"]) for row in read(timeline)[1:]] == [(1, "one"), (2, "")]
