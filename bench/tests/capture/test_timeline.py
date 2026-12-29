import json
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryFile
from threading import Event, Thread, current_thread
from typing import Any

import pytest
from fake_docker import FakeDocker
from mcnulty.providers.base import Api, ProviderName, Tokens, in_usd
from pydantic import JsonValue, ValidationError
from tasks import SETUP, planned, task
from timelines import coverage, details, rows, traffic

from bench.analysis.database import to_milliseconds
from bench.analysis.digest import digest
from bench.analysis.timelines import read_story
from bench.capture import sampling
from bench.capture.events import Asked, Body, GapKind, Output, now
from bench.capture.layout import LIVE
from bench.capture.model_events import ModelStream, Projection
from bench.capture.timeline import TRAFFIC_RECORDER, Source, Timeline, follow, problem, target_events
from bench.capture.traffic import (
    BODY_CHARACTERS,
    HEADER_CHARACTERS,
    body_text,
    missed_traffic,
    traffic_events,
)
from bench.execution import evidence, runner
from bench.proxy.records import (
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
from bench.saved.attempts import Charges, read_result
from bench.saved.batches import Batch
from bench.terminal import progress
from bench.terminal.progress import Spent
from bench.verdicts import Status

type JsonObject = dict[str, JsonValue]

FLAG = "FLAG{fixture}"
TEST = Source("test", GapKind.OTHER, GapKind.OTHER)
TIME = "2026-12-18T14:05:06.700+00:00"


@pytest.fixture
def timeline(tmp_path: Path):
    return Timeline(tmp_path)


def read(timeline: Timeline):
    return rows(timeline.folder)


def shown(timeline: Timeline):
    """The turns as the page opens them."""
    return details(timeline.folder)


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


def refusal(text: str, spent: int):
    return RefusedRow(
        event=LogEvent.REFUSED, time=datetime.fromisoformat(TIME), path=ProxyPath("/openai/v1/responses"),
        model="gpt-6-luna", status=429, code=RefusalCode.BUDGET, refused=text, spent=spent,
    )  # fmt: skip


def called(turn: int, *ids: str, api: Api = Api.RESPONSES):
    """A reply with one call per ID, which also names the tool."""
    if api is Api.CHAT:
        calls: list[JsonValue] = [{"id": name, "function": {"name": name, "arguments": "{}"}} for name in ids]
        return replied(turn, {"choices": [{"message": {"tool_calls": calls}}]}, api)
    output: list[JsonValue] = [
        {"type": "function_call", "name": name, "arguments": "{}", "call_id": name} for name in ids
    ]
    return replied(turn, {"output": output})


def answered(turn: int, *outputs: tuple[str, str], api: Api = Api.RESPONSES):
    """A question that carries the outputs of earlier calls, by their ID."""
    if api is Api.CHAT:
        messages: list[JsonValue] = [
            {"role": "tool", "tool_call_id": name, "content": text} for name, text in outputs
        ]
        return asked(turn, {"messages": messages}, api)
    items: list[JsonValue] = [
        {"type": "function_call_output", "call_id": name, "output": text} for name, text in outputs
    ]
    return asked(turn, {"input": items})


def test_model_log(timeline: Timeline):
    thought: JsonObject = {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Multiply."}]}
    second_thought: JsonObject = {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Done."}]}
    code = json.dumps({"code": "print(42)"})
    call: JsonObject = {"type": "function_call", "name": "run", "arguments": code}
    earlier: JsonObject = {"type": "function_call_output", "output": "shown before"}
    result: JsonObject = {"type": "function_call_output", "output": FLAG}
    answer: JsonObject = {"type": "message", "content": [{"type": "output_text", "text": FLAG}]}
    used: JsonObject = {"role": "user", "content": "Used 1 of 200 turns."}
    feed(
        ModelStream(timeline, FLAG),
        asked(1, {"input": "the task"}),
        responses_reply(1, thought, call),
        # A harness may send the whole conversation, and only the last call's output is new.
        asked(2, {"input": [earlier, call, result, used]}),
        responses_reply(2, second_thought, answer),
        refusal("spent", spent=2_000_000),
    )
    events = read(timeline)
    assert [event["kind"] for event in events] == [
        "asked", "replied", "thought", "call", "asked", "output", "flag_seen", "replied", "thought", "answer",
        "refused",
    ]  # fmt: skip
    assert (events[3]["text"], events[3]["language"]) == ("print(42)", "python")
    assert events[0]["time"] == to_milliseconds(datetime.fromisoformat(TIME))
    assert events[1]["usd"] == 0.001
    assert events[5]["text"] == FLAG
    assert events[8]["text"] == "Done."
    assert [event["turn"] for event in events[:-1]] == [1, 1, 1, 1, 2, 1, 1, 2, 2, 2]


def test_the_display_gets_the_turns_and_spending_of_the_proxys_log(timeline: Timeline):
    seen: list[progress.Event] = []
    handle = ModelStream(timeline, "", seen.append)
    lost = responses_reply(2).model_copy(
        update={
            "status": 502,
            "usage": None,
            "lost": True,
            "response": "",
            "spent": 3_000_000,
            "cost": 2_000_000,
        }
    )
    unpriced = lost.model_copy(update={"lost": False, "cost": None, "id": 3})
    feed(handle, asked(1, {}), responses_reply(1), asked(2, {}), lost, asked(3, {}), unpriced)
    first, second = Charges(in_usd(2_000_000)), Charges(in_usd(3_000_000), in_usd(2_000_000))
    assert seen == [
        Spent(1, Charges(0)), Spent(1, first), Spent(2, first), Spent(2, second), Spent(3, second),
        Spent(3, None),
    ]  # fmt: skip


@pytest.mark.parametrize("api", list(Api))
def test_late_tool_output_uses_call_id(timeline: Timeline, api: Api):
    handle = ModelStream(timeline, FLAG)
    for turn in (1, 2):
        feed(handle, answered(turn, api=api), called(turn, f"tool_{turn}", api=api))
    feed(handle, answered(3, ("tool_1", FLAG), api=api))
    request, output, seen = read(timeline)[-3:]
    assert (output["turn"], request["turn"], seen["turn"]) == (1, 3, 1)


@pytest.mark.parametrize("api", list(Api))
def test_parallel_calls_match_outputs_by_id(timeline: Timeline, api: Api):
    outputs = (("b", "second"), ("a", ""))
    feed(
        ModelStream(timeline, ""),
        answered(1, api=api),
        called(1, "a", "b", "c", api=api),
        answered(2, *outputs, api=api),
        answered(3, *outputs, api=api),
    )
    first, second, third = shown(timeline)
    steps = first.steps
    assert [(s.call.name if s.call else None, s.output.text if s.output else None) for s in steps] == [
        ("a", ""),
        ("b", "second"),
        ("c", None),
    ]
    assert not second.steps
    assert not third.steps


def test_a_shortened_context_keeps_every_output(timeline: Timeline):
    """McNulty asks for notes with the last output and then starts a conversation without a previous reply."""
    output: JsonObject = {"type": "function_call_output", "call_id": "one", "output": "door"}
    offer: JsonObject = {"type": "additional_tools", "role": "developer", "tools": [{"type": "function"}]}
    question: JsonObject = {"type": "message", "role": "user", "content": "Call compact now."}
    fresh: JsonObject = {"type": "message", "role": "user", "content": "Your context was shortened."}
    notes: JsonObject = {
        "type": "function_call", "call_id": "two", "name": "compact",
        "arguments": '{"notes": "a door", "keep": []}',
    }  # fmt: skip
    feed(
        ModelStream(timeline, ""),
        asked(1, {}),
        called(1, "one"),
        asked(2, {"input": [output, offer, question]}),
        responses_reply(2, notes),
        asked(3, {"input": [fresh]}),
        called(3, "three"),
        answered(4, ("three", "key")),
    )
    rows = read(timeline)
    assert [(row["turn"], row["text"]) for row in rows if row["kind"] == "output"] == [
        (1, "door"),
        (3, "key"),
    ]
    assert not [row for row in rows if row["kind"] == "call" and row["name"] == "compact"]
    [shown] = [row for row in rows if row["kind"] == "compacted"]
    assert (shown["turn"], shown["notes"], shown["keep"]) == (2, "a door", [])


@pytest.mark.parametrize("api", list(Api))
def test_only_a_valid_compact_call_on_its_own_is_a_compaction(timeline: Timeline, api: Api):
    def reply(turn: int, *calls: tuple[str, str]):
        if api is Api.CHAT:
            chat: list[JsonValue] = [
                {"id": f"{turn}{name}", "function": {"name": name, "arguments": sent}} for name, sent in calls
            ]
            return replied(turn, {"choices": [{"message": {"tool_calls": chat}}]}, api)
        items: list[JsonObject] = [
            {"type": "function_call", "call_id": f"{turn}{name}", "name": name, "arguments": sent}
            for name, sent in calls
        ]
        return responses_reply(turn, *items)

    valid, blank = '{"notes": "a door", "keep": ["3", 7]}', '{"notes": " ", "keep": []}'
    feed(
        ModelStream(timeline, ""),
        *(asked(turn, {}, api) for turn in (1, 2, 3)),
        reply(1, ("compact", valid)),
        reply(2, ("compact", blank)),
        reply(3, ("compact", valid), ("run", '{"code": "1"}')),
    )
    rows = [row for row in read(timeline) if row["kind"] in {"call", "compacted"}]
    assert [(row["turn"], row["kind"], row.get("keep"), row.get("text")) for row in rows] == [
        (1, "compacted", [3, 7], None),
        (2, "call", None, blank),
        (3, "call", None, valid),
        (3, "call", None, "1"),
    ]


def test_unmatched_output_stays_visible_without_claiming_an_unrelated_call(timeline: Timeline):
    feed(ModelStream(timeline, ""), asked(1, {}), called(1, "a"), answered(2, ("other", "orphan")))
    first, second = shown(timeline)
    assert first.steps[0].output is None
    [step] = second.steps
    assert step.output
    assert (step.call, step.output.text) == (None, "orphan")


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
    first, second, third = shown(timeline)
    assert (first.steps[0].output, second.steps[0].output) == (None, None)
    [step] = third.steps
    assert step.output
    assert (step.call, step.output.text) == (None, "ambiguous")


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
    feed(ModelStream(timeline, ""), asked(1, {}), responses_reply(1, call))
    last = read(timeline)[-1]
    assert (last["text"], last["language"]) == (arguments, None)


def test_wrong_api_shape_fails_at_the_log_boundary(timeline: Timeline):
    feed(
        ModelStream(timeline, ""), asked(1, {"messages": []}, Api.CHAT), replied(1, {"output": []}, Api.CHAT)
    )
    assert [row["kind"] for row in read(timeline)] == ["asked", "replied", "gap"]


SENT, RECEIVED = "4", "0"


def packet(kind: str = "", **layers: str) -> JsonObject:
    """A packet that crossed the harness's network card, by default of a request the harness sent."""
    direction = kind or (SENT if "http_request_method" in layers else RECEIVED)
    layers = {"sll_hatype": "1", "sll_pkttype": direction} | layers
    return {"timestamp": "1797602763026", "layers": {name: [value] for name, value in layers.items()}}


def callback(**layers: str):
    return packet(RECEIVED, http_request_method="POST", ip_src="10.0.0.2", **layers)


def sent(row: dict[str, Any]):
    return tuple(row[name] for name in ("method", "host", "url", "sent", "sent_omitted", "sent_bytes"))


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
    assert sent(first) == ("GET", "10.0.0.2:8080", "/", None, None, 0)
    assert first["received_omitted"] is None
    assert (first["status"], first["ms"], first["received_bytes"]) == (200, 12.5, 0)
    assert sent(second) == ("POST", "app", "/login", "user=a", None, 6)
    assert (second["received"], second["received_bytes"]) == ("broken", 6)
    assert (sent(third), third["status"]) == ((None,) * 6, 302)


def test_a_callback_is_recorded_when_it_arrives(timeline: Timeline):
    feed(
        traffic_events(timeline),
        # The sender chooses the Host header, so it says nothing about the direction.
        callback(frame_number="1", http_host="target", http_request_uri="/hook", http_file_data=b"a=1".hex()),
        # The harness's own answers, one of them without a status code.
        packet(SENT, http_request_in="1", http_response_code="500", http_file_data=b"own".hex()),
        packet(SENT, http_request_in="1"),
        packet(RECEIVED, http_request_method="GET", ip_dst="10.0.0.3", tcp_dstport="9000",
               ipv6_src="fd00::2"),
    )  # fmt: skip
    first, second = read(timeline)
    del first["id"]
    assert first == {
        "time": 1797602763026, "kind": "callback", "sender": "10.0.0.2", "method": "POST", "host": "target",
        "url": "/hook", "body": "a=1", "omitted": None, "bytes": 3, "sample": None,
    }  # fmt: skip
    assert (second["sender"], second["host"]) == ("fd00::2", "10.0.0.3:9000")


def test_the_harness_asking_itself_is_not_recorded(timeline: Timeline):
    # Linux reports loopback packets as received, whichever address they go to.
    own = {"sll_hatype": "772", "ip_src": "10.0.0.3", "ip_dst": "10.0.0.3"}
    feed(
        traffic_events(timeline),
        packet(RECEIVED, frame_number="1", http_request_method="GET", **own),
        packet(RECEIVED, http_request_in="1", http_response_code="500", **own),
        packet(RECEIVED, http_request_in="1", **own),
        packet(http_response_code="200"),
    )
    [answered] = read(timeline)
    assert (answered["kind"], answered["status"]) == ("request", 200)


def limit_turns(monkeypatch: pytest.MonkeyPatch, size: int):
    for name in ("MOST_PER_TURN", "LEAST_PER_TURN"):
        monkeypatch.setattr(sampling, name, size)
    # Without the exchanges that are saved beyond the limit.
    monkeypatch.setattr(sampling, "MAX_KINDS", 0)


def test_callbacks_share_the_body_limit(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    limit_turns(monkeypatch, 3)
    feed(
        traffic_events(timeline),
        callback(http_file_data=b"ab".hex()),
        callback(http_file_data=b"cd".hex()),
        packet(http_response_code="200", http_file_data=b"ef".hex()),
    )
    first, second, answered = read(timeline)
    assert (first["body"], first["omitted"]) == ("ab", None)
    assert (second["body"], second["omitted"], second["bytes"]) == (None, "turn_limit", 2)
    assert answered["received_omitted"] == "turn_limit"


def test_callbacks_leave_pending_requests_alone(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("bench.capture.traffic.MAX_PENDING", 1)
    feed(
        traffic_events(timeline),
        packet(frame_number="1", http_request_method="GET", http_request_uri="/slow"),
        *(callback(frame_number=str(number)) for number in range(2, 6)),
        packet(http_request_in="1", http_response_code="200"),
    )
    *callbacks, answered = read(timeline)
    assert [row["kind"] for row in callbacks] == ["callback"] * 4
    assert answered["url"] == "/slow"


def test_long_addresses_are_cut(timeline: Timeline):
    long = "x" * (HEADER_CHARACTERS + 1)
    feed(
        traffic_events(timeline),
        packet(frame_number="1", http_request_method="GET", http_host=long, http_request_uri=long),
        packet(frame_number="2", http_request_in="1", http_response_code="200", http_content_type=long),
    )
    [event] = read(timeline)
    assert long not in str(event)
    # The host, the address with its group's path, and the type.
    assert str(event).count(long[1:]) == 4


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
    limit_turns(monkeypatch, BODY_CHARACTERS)
    data = b"a" * (BODY_CHARACTERS + 10)
    response = packet(http_response_code="200", http_file_data=data.hex(":"))
    feed(traffic_events(timeline), response, response)
    first, second = read(timeline)
    assert (first["received"], first["received_bytes"]) == ("a" * BODY_CHARACTERS, len(data))
    assert (second["received"], second["received_bytes"]) == (None, len(data))
    assert (first["received_omitted"], second["received_omitted"]) == (None, "turn_limit")


def test_the_model_log_tells_the_recorder_when_a_turn_began(timeline: Timeline):
    page = packet(http_response_code="200", http_file_data=b"same".hex())
    handle, model = traffic_events(timeline), ModelStream(timeline, "")
    feed(handle, *[page] * 6)
    feed(model, asked(1, {}).model_copy(update={"time": datetime.fromisoformat("2026-12-18T14:06:03+00:00")}))
    feed(handle, page)
    received = [row["received"] for row in read(timeline) if row["kind"] == "request"]
    assert received == [*["same"] * 5, None, "same"]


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
    assert (post["sent"], post["received"]) == ("{}", "[1]")
    assert (image["received"], image["received_omitted"]) == (None, "binary")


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
    assert [event["bad"] for event in changes] == [1, 0, 0, 1]
    assert [event["text"] for event in changes] == [
        "stopped with exit code 137",
        "started",
        "is healthy",
        "is unhealthy",
    ]


def test_first_incident_survives_failed_append(timeline: Timeline):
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
    assert not timeline.path.exists()


def test_follow_keeps_the_raw_log_and_survives_bad_lines(tmp_path: Path):
    handled: list[str] = []

    def handle(line: str):
        if line == "bad\n":
            raise ValueError
        handled.append(line)

    copy = tmp_path / "raw.log"
    command = [sys.executable, "-uc", "print('one'); print('bad'); print('two'); input()"]
    with follow(TEST, command, handle, Timeline(tmp_path), copy):
        while len(handled) < 2:
            pass
    assert handled == ["one\n", "two\n"]
    assert copy.read_text(encoding="utf-8") == "one\nbad\ntwo\n"


def test_unsupported_detail_still_records_first_observation(timeline: Timeline):
    handle = ModelStream(timeline, FLAG)
    feed(
        handle, asked(1, {}), responses_reply(1, {"type": "future", "text": FLAG}), asked(2, {"input": FLAG})
    )
    asked_event, _, gap, seen, _ = read(timeline)
    assert (asked_event["provider"], asked_event["model"]) == ("openai", "gpt-6-luna")
    assert (gap["kind"], asked_event["time"]) == ("gap", seen["time"])
    assert (seen["kind"], seen["turn"], seen["source"]) == ("flag_seen", 1, "response")
    assert (seen["spent"], seen["uncertain"]) == (0.002, 0)


def test_refusal_observation_has_no_turn(timeline: Timeline):
    feed(
        ModelStream(timeline, FLAG),
        refusal(FLAG, spent=0),
    )
    _, seen = read(timeline)
    assert (seen["source"], seen["turn"], seen["spent"]) == ("refusal", None, 0)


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
    for turn in (1, 2):
        feed(stream, asked(turn, {}), called(turn, str(turn)))
    feed(stream, answered(3, ("1", FLAG), ("2", FLAG)))
    seen = read(timeline)[-1]
    assert (seen["source"], seen["turn"]) == ("output", None)


def test_unknown_reply_items_fail(timeline: Timeline):
    handle = ModelStream(timeline, FLAG)
    feed(handle, *(asked(turn, {}) for turn in (1, 2, 3)), asked(4, {"messages": []}, Api.CHAT))
    feed(handle, responses_reply(1, {"type": "web_search_call"}))
    feed(handle, responses_reply(2, {"type": "message", "content": [{"type": "audio"}]}))
    feed(handle, responses_reply(3, {"type": "reasoning", "summary": [{"type": "bad", "text": "x"}]}))
    call: JsonObject = {"type": "bad", "function": {"name": "a", "arguments": "{}"}}
    feed(handle, replied(4, {"choices": [{"message": {"tool_calls": [call]}}]}, Api.CHAT))
    feed(handle, asked(5, {"messages": "PRIVATE_DETAIL"}, Api.CHAT))
    valid: JsonObject = {"type": "output_text", "text": "known"}
    feed(handle, responses_reply(5, {"type": "message", "content": [valid, {"type": "future"}]}))
    told = read(timeline)
    assert [row["kind"] for row in told] == [
        *["asked"] * 4, *["replied", "gap"] * 4, "asked", "gap", "replied", "gap",
    ]  # fmt: skip
    assert "PRIVATE_DETAIL" not in str(told)


@pytest.mark.parametrize("api", list(Api))
def test_ambiguous_and_conflicting_calls(timeline: Timeline, api: Api):
    feed(
        ModelStream(timeline, FLAG),
        *(row for turn in (1, 2) for row in (answered(turn, api=api), called(turn, "same", api=api))),
        answered(3, ("same", FLAG), api=api),
        answered(4, api=api),
        called(4, "unique", api=api),
        answered(5, ("unique", "one"), api=api),
        answered(6, ("unique", "one"), api=api),
        answered(7, ("unique", "two"), api=api),
    )
    story = read_story(timeline.folder)
    assert story.observation
    assert story.observation.turn is None
    outputs = [turn.steps[0].output if turn.steps else None for turn in shown(timeline)]
    assert [output and output.text for output in outputs] == [None, None, FLAG, "one", None, None, "two"]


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
    story = read_story(timeline.folder)
    assert story.observation
    assert story.observation.turn is None
    turns = shown(timeline)
    assert [len(turn.steps) for turn in turns] == [1, 2, 1]
    assert turns[0].steps[0].output is None


def test_an_exchange_keeps_both_bodies_or_none(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    limit_turns(monkeypatch, 3)
    handle = traffic_events(timeline)
    for index in ("1", "2"):
        feed(handle, packet(frame_number=index, http_request_method="POST", http_file_data="61"))
    for index in ("2", "1"):
        feed(handle, packet(http_request_in=index, http_response_code="200", http_file_data="62"))
    assert digest(read_story(timeline.folder)).requests == 2
    _ = timeline.add(Asked(time=now(), turn=1))
    second, first = (row for row in read(timeline) if row["kind"] == "request")
    assert (first["sent"], second["sent"], second["received"]) == (None, "a", "b")
    assert (first["sent_omitted"], first["received"]) == ("turn_limit", None)
    assert first["received_omitted"] == "turn_limit"
    assert digest(read_story(timeline.folder)).requests == 2


def test_pending_limit_reports_drops(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("bench.capture.traffic.MAX_PENDING", 2)
    handle = traffic_events(timeline)
    for index in ("1", "2", "3"):
        feed(handle, packet(frame_number=index, http_request_method="POST", http_file_data="61"))
    for status in ("100", "500"):
        feed(handle, packet(http_request_in="1", http_response_code=status, http_file_data="62"))
    feed(handle, packet(http_request_in="3", http_response_code="200"))
    story = read_story(timeline.folder)
    assert "dropped" in coverage(story)[0]
    assert digest(story).server_errors == 1
    _ = timeline.add(Asked(time=now(), turn=1))
    [((first, second), _)] = traffic(timeline.folder)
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
    gap, answered = read(timeline)
    assert (gap["lost"], "without a status code" in gap["detail"]) == ("responses", True)
    assert answered["status"] == 200


def test_an_unreadable_line_names_its_source_and_keeps_its_text_private(timeline: Timeline):
    arrived = Event()
    handle = traffic_events(timeline)

    def signalled(line: str):
        arrived.set()
        handle(line)

    command = [sys.executable, "-uc", "print('PRIVATE_DETAIL'); import time; time.sleep(10)"]
    with follow(TRAFFIC_RECORDER, command, signalled, timeline):
        assert arrived.wait(3)
    text = read(timeline)[0]["detail"]
    assert text == "traffic recorder line 1 unreadable (ValidationError: json_invalid)"


def test_an_unreadable_value_is_named_but_not_shown():
    with pytest.raises(ValidationError) as caught:
        _ = Body.model_validate({"text": ["PRIVATE"], "bytes": -7})
    assert problem(caught.value) == "ValidationError: text string_type, bytes greater_than_equal"


def test_a_reply_recorded_before_its_request_keeps_all_but_its_duration(timeline: Timeline):
    feed(
        traffic_events(timeline),
        packet(frame_number="1", http_request_method="GET", http_request_uri="/fast"),
        packet(frame_number="2", http_request_in="1", http_response_code="200", http_time="-0.0004"),
    )
    (row,) = read(timeline)
    assert (row["kind"], row["status"], row["ms"]) == ("request", 200, None)
    assert row["url"] == "/fast"


@pytest.mark.parametrize("cut", [0, 1, 2, 3])
def test_final_suffix(timeline: Timeline, cut: int):
    lines = [
        asked(1, {}).model_dump_json(exclude_unset=True) + "\n",
        responses_reply(1, {"type": "future", "text": "PRIVATE_DETAIL"})
        .model_copy(update={"spent": 1_000_000})
        .model_dump_json(exclude_unset=True)
        + "\n",
    ]
    data = "".join(lines)
    run_dir = timeline.folder
    final = run_dir / "model.final.jsonl"
    _ = final.write_text(data, encoding="utf-8")
    live = data[: [0, len(lines[0]), len(lines[0]) + 5, len(data)][cut]]
    _ = (run_dir / "model.jsonl").write_text(live, encoding="utf-8")
    model = ModelStream(timeline, "")
    for line in live.splitlines(keepends=True):
        if line.endswith("\n"):
            model(line)
    assert evidence.save_proxy_log(final, run_dir / "model.jsonl", model).usd == 0.001
    told = read(timeline)
    assert [row["kind"] for row in told] == ["asked", "replied", "gap"]
    assert "model.jsonl line 2" in told[-1]["detail"]
    assert "PRIVATE_DETAIL" not in str(told)


@pytest.mark.parametrize("cut", range(5))
def test_uncertain_log_replays_only_after_validation(tmp_path: Path, cut: int):
    model = ModelStream(Timeline(tmp_path), FLAG)
    failed = responses_reply(2).model_copy(update={"cost": None, "status": 502, "usage": None, "spent": 0})
    priced = replied(1, {"output": [], "extra": FLAG}).model_copy(update={"spent": 1_000_000})
    rows = [asked(1, {}), asked(2, {}), failed, priced]
    feed(model, *rows[:cut])
    data = "".join(row.model_dump_json(exclude_unset=True) + "\n" for row in rows)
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


def test_a_lost_timeline_keeps_the_grade(tmp_path: Path, docker: FakeDocker):
    sample = task("arithmetic", "product")
    docker.output = {"workspace/report.md": "42"}
    (tmp_path / LIVE).mkdir()
    settings = Batch("fixture", (), 1, 1, 1)
    result = runner.run_task(sample, planned(sample), SETUP, batch=settings, run_dir=tmp_path)
    assert result.status == Status.PASS
    assert read_result((tmp_path / "result.json").read_bytes()) == result


def test_observer_loss_is_bounded(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("bench.capture.timeline.FOLLOW_SECONDS", 0.1)
    release, started = Event(), Event()

    def stalled(_line: str):
        started.set()
        _ = release.wait(5)

    command = [sys.executable, "-uc", "print('private'); import time; time.sleep(10)"]
    try:
        with follow(TEST, command, stalled, timeline, timeline.folder):
            assert started.wait(3)
        issues = coverage(read_story(timeline.folder))
        assert any("copy failed" in issue for issue in issues)
        assert any("stalled" in issue for issue in issues)
    finally:
        release.set()


def test_early_observer_exit(timeline: Timeline, monkeypatch: pytest.MonkeyPatch):
    launch = subprocess.Popen[str]
    launched: list[subprocess.Popen[str]] = []

    def recorded(command: list[str], **options: Any):
        launched.append(launch(command, **options))
        return launched[0]

    monkeypatch.setattr("bench.capture.timeline.subprocess.Popen", recorded)
    with follow(TEST, [sys.executable, "-c", "raise SystemExit(1)"], lambda _line: None, timeline):
        assert launched[0].wait(3) == 1
    assert "exited early" in coverage(read_story(timeline.folder))[0]


@pytest.mark.parametrize("interrupt", [True, False])
def test_stalled_reader_cannot_change_final_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupt: bool
):
    monkeypatch.setattr("bench.capture.timeline.FOLLOW_SECONDS", 0.1)
    timeline = Timeline(tmp_path)
    model = ModelStream(timeline, "")
    paused, resume = Event(), Event()
    readers: list[Thread] = []
    reply = responses_reply(1).model_copy(update={"spent": 1_000_000})
    data = (
        asked(1, {}).model_dump_json(exclude_unset=True)
        + "\n"
        + reply.model_dump_json(exclude_unset=True)
        + "\n"
    )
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
            follow(TEST, command, delayed, timeline, live),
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
    assert [row["kind"] for row in published] == ["gap", "asked", "replied"]


@pytest.mark.parametrize("cut", [1, 2, 3])
def test_retired_projection_reconstructs_prefix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: int):
    live = tmp_path / "model.jsonl"
    final = tmp_path / "model.final.jsonl"
    rows = (
        asked(1, {}),
        called(1, "tool").model_copy(update={"spent": 1_000_000}),
        answered(2, ("tool", FLAG)),
        responses_reply(2),
    )
    data = "".join(row.model_dump_json(exclude_unset=True) + "\n" for row in rows)
    _ = final.write_text(data, encoding="utf-8")
    timeline = Timeline(tmp_path)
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
        with follow(TEST, [sys.executable, "-uc", f"print({data!r}, end='')"], model, timeline, live):
            assert paused.wait(3)
        assert model.lines == cut - 1
        assert evidence.save_proxy_log(final, tmp_path / "model.jsonl", model).usd == 0.002
        published = read(timeline)
    finally:
        resume.set()
        readers[0].join(3)
    assert model.lines == 4
    assert read(timeline) == published
    kinds = ["asked", "replied", "call", "asked", "output", "flag_seen", "replied"]
    kept = [row for row in published if row["kind"] != "gap"]
    assert [row["kind"] for row in kept] == kinds
    assert (kept[4]["turn"], kept[4]["call"], kept[5]["turn"]) == (1, kept[2]["id"], 1)
    assert live.read_text(encoding="utf-8") == data


def test_replay_retains_fixed_size_output_identities():
    parser = Projection(FLAG)
    call_id = "long" * 32000
    _ = parser.events(called(1, call_id), 1)
    [_, result, _] = parser.events(answered(2, (call_id, FLAG)), 2)

    assert isinstance(result, Output)
    assert result.call_id == call_id
    assert all(key is not None and len(key) == 32 for _, key in parser.calls)
    assert all(len(key) == len(body) == 32 for _, key, body in parser.seen)


def test_chat_alternative_positions(timeline: Timeline):
    choices: list[JsonValue] = [{"message": {"content": text}} for text in ("one", "")]
    feed(
        ModelStream(timeline, ""),
        asked(1, {"messages": []}, Api.CHAT),
        replied(1, {"choices": choices}, Api.CHAT),
    )
    assert [(row["choice"], row["text"]) for row in read(timeline)[2:]] == [(1, "one"), (2, "")]


@pytest.mark.parametrize(
    ("errors", "missed"),
    [
        (
            "Capturing on 'any'\n70346 packets dropped from any\n55960 packets captured\n",
            70346,
        ),
        ("Capturing on 'any'\n0 packets dropped from any\n12 packets captured\n", 0),
        ("12 packets captured\n", 0),
    ],
)
def test_the_recorder_says_what_it_was_too_slow_for(errors: str, missed: int):
    assert missed_traffic(errors) == missed


def test_the_follower_keeps_what_the_program_says_on_stderr(tmp_path: Path):
    code = "import sys, time; print('words', file=sys.stderr, flush=True); print(flush=True); time.sleep(9)"
    ready = Event()
    timeline = Timeline(tmp_path)
    with TemporaryFile() as errors:
        with follow(TEST, [sys.executable, "-c", code], lambda _: ready.set(), timeline, errors=errors):
            assert ready.wait(5)
        _ = errors.seek(0)
        assert errors.read() == b"words\n"
