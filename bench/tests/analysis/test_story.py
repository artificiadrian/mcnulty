from datetime import timedelta
from typing import get_args

import pytest
from pydantic import ValidationError
from timelines import EVENTS, START, asked, ended, event, finished, found, harness_ended, replied, request

from bench.analysis import timelines
from bench.analysis.digest import TRAFFIC_SLICES, StopCause, Stretch, digest
from bench.analysis.story import tell
from bench.analysis.timelines import Reading
from bench.capture import events
from bench.capture.events import Kind, TimelineEvent
from bench.dashboard.turns import FIRST_LINE_CHARS, SHOWN_CHARS, TURN_BARS, clip, describe_turn, show_turn
from bench.verdicts import Status


def test_missing_time_and_invalid_tokens_are_coverage_losses():
    seen = event(4, "flag_seen", turn=1, source="response")
    rows = [
        b'{"kind":"harness_started"}',
        b'{"kind":"harness_started","time":"2026-12-18T07:00:00"}',
        asked(1).model_dump_json().encode(),
        b'{"kind":"flag_seen"}',
        replied(2).model_copy(update={"input_tokens": -1}).model_dump_json().encode(),
        replied(3).model_dump_json().encode(),
        seen.model_dump_json().encode(),
        finished(Status.PASS).model_dump_json().encode(),
    ]
    story = tell(timelines.read_events(rows, live=False))
    assert story.harness_started is None
    assert story.observation
    assert story.observation.time == seen.time
    assert digest(story).input_tokens == 10
    assert story.coverage == tuple(f"Invalid events.jsonl line {number}" for number in (1, 2, 4, 5))


@pytest.mark.parametrize("field", ["status", "received_bytes", "bytes", "ms"])
def test_invalid_traffic_keeps_other_turn_detail(field: str):
    valid = request(2, "/", 200).model_dump_json()
    before = '"status":200' if field == "status" else '"ms":1.0' if field == "ms" else f'"{field}":0'
    damaged = valid.replace(before, f'"{field}":-1')
    lines = [
        asked(1).model_dump_json(),
        damaged,
        valid,
        replied(3).model_dump_json(),
        finished(Status.FAIL).model_dump_json(),
    ]
    story = tell(timelines.read_events((line.encode() for line in lines), live=False))
    assert story.coverage == ("Invalid events.jsonl line 2",)
    assert len(story.turns[0].requests) == 1
    assert story.turns[0].facts.usd == 0.5


def test_events_become_turns():
    story = tell(EVENTS)
    first, second = story.turns
    assert [request.sent and request.sent.url for request in first.requests] == ["/early", "/"]
    [step] = first.steps
    assert step.call is not None
    assert (step.call.name, step.call.text, step.output) == ("python", "print(1)", "the flag")
    # The dashboard shares stories between requests.
    with pytest.raises(ValidationError, match="frozen"):
        step.output = "changed"
    assert first.facts.ended == second.facts.asked
    assert (second.answer, second.facts.ended) == ("done", found(story.end).time)
    assert story.incidents[0].turn == 1


def test_a_package_download_is_no_request_to_the_target():
    package = event(2, "package", file="shape_kit-1.2-py3-none-any.whl", size=9)
    [first, second] = tell([asked(1), request(1.5, "/", 200), package, asked(3, 2)]).turns
    assert first.packages == (package,)
    assert first.statuses == {"2xx": 1}
    assert not second.packages
    assert digest(tell([asked(1), package])).requests == 0


def test_overlapping_replies_use_request_ids_and_keep_display_numbers_dense():
    story = tell(
        [
            asked(1, 2),
            asked(2, 4),
            replied(3, 4),
            event(3, "answer", turn=4, text="second"),
            event(4, "replied", turn=2, usd=0.25, total_usd=0.75, input_tokens=20, output_tokens=5),
            event(4, "thought", turn=2, text="first thought"),
            event(4, "call", turn=2, name="python", text="print(1)", language="python"),
            event(5, "output", turn=2, call_index=0, text="1"),
            event(5, "flag_seen", turn=2),
            event(6, "answer", turn=3, text="missing request"),
            event(6, "failed", turn=3, status=502, text="orphan"),
            harness_ended(7, 0),
        ]
    )
    first, second = story.turns
    [step] = first.steps
    assert step.call is not None
    assert (first.facts.number, first.facts.thought) == (1, "first thought")
    assert (step.call.text, step.output) == ("print(1)", "1")
    assert (second.facts.number, second.answer) == (2, "second")
    assert (second.facts.failure, second.facts.usd) == ("", 0.5)
    assert first.facts.ended is not None
    assert first.facts.replied is not None
    assert first.facts.ended >= first.facts.replied
    assert story.observation
    assert story.observation.turn == 1
    facts = digest(story)
    assert (facts.spent, facts.input_tokens, facts.output_tokens) == (0.75, 30, 5)


@pytest.mark.parametrize("cut", range(5))
@pytest.mark.parametrize("charge", [0, None])
@pytest.mark.parametrize("second", [5, 9])
def test_exit_position_does_not_change_turns(cut: int, charge: int | None, second: int):
    failure = event(second, "failed", turn=2, status=502, text="failed", usd=charge)
    rows = [asked(1), replied(2), asked(3, 2), failure]
    ended = harness_ended(7, 0)
    story = tell([*rows[:cut], ended, *rows[cut:]])
    first, last = story.turns
    assert first.facts.ended == last.facts.asked
    assert last.facts.ended == max(ended.time, failure.time)
    assert last.facts.replied == failure.time


def test_late_failure_belongs_to_the_earlier_request():
    story = tell([asked(1), asked(2, 2), replied(3, 2), event(4, "failed", turn=1, status=502, text="late")])
    first, second = story.turns
    assert (first.facts.failure, second.facts.failure) == ("502: late", "")


def test_missing_request_keeps_known_spending_without_charging_another_turn():
    story = tell([asked(1, 2), replied(2, 1)])
    assert story.turns[0].facts.usd is None
    assert digest(story).spent == 0.5


def test_the_page_gets_the_start_of_a_long_output_and_its_size():
    long = "line\n" * SHOWN_CHARS
    assert dict(clip(long)) == {"text": long[:SHOWN_CHARS], "lines": SHOWN_CHARS + 1, "chars": len(long)}
    assert dict(clip("a\nb")) == {"text": "a\nb", "lines": 2, "chars": 3}


def test_a_row_carries_only_the_start_of_very_long_text():
    long = "x" * 1_000_000
    story = tell(
        [
            asked(1),
            event(2, "thought", turn=1, text=long),
            event(2, "call", turn=1, name="python", text=f"{long}\nsecond", language="python"),
            event(3, "failed", turn=1, status=502, text=long),
        ]
    )
    [turn] = story.turns
    row = describe_turn(turn)
    assert row.first_line == "x" * FIRST_LINE_CHARS + "…"
    assert row.facts.thought == "x" * SHOWN_CHARS + "… (first 100,000 of 1,000,000 characters)"
    assert row.facts.failure.startswith("502: xxx")
    assert row.facts.failure.endswith("… (first 100,000 of 1,000,005 characters)")
    short = describe_turn(tell(EVENTS).turns[0])
    assert (short.first_line, short.facts) == ("print(1)", tell(EVENTS).turns[0].facts)


def test_a_flag_in_a_question_came_from_the_turn_before():
    story = tell(EVENTS)
    assert story.models == ("openai/sample",)
    seen = digest(story).observation
    assert seen
    assert (seen.turn, seen.source, seen.spent, seen.uncertain) == (1, "output", 0.5, True)
    assert seen.time == START + timedelta(seconds=5)
    assert story.spent == 1
    seen_in_reply = [item for item in EVENTS if item.kind != "flag_seen"]
    seen_in_reply.insert(-1, event(6, "flag_seen", turn=2))
    seen = tell(seen_in_reply).observation
    assert seen
    assert seen.turn == 2


def test_late_observation_preserves_settled_cost_without_guessing_an_origin():
    story = tell(
        [
            asked(1),
            asked(2, 2),
            replied(3, 2),
            harness_ended(4, 0),
            event(5, "flag_seen", source="refusal", spent=0.5, uncertain=True),
            event(6, "replied", turn=1, usd=0.3, total_usd=0.8, input_tokens=1, output_tokens=1),
            event(7, "flag_seen", turn=1, source="response", spent=0.8),
        ]
    )
    seen = digest(story).observation
    assert seen
    assert seen.source == "refusal"
    assert seen.turn is None
    assert seen.time > found(story.end).time
    assert (seen.spent, seen.uncertain, story.spent) == (0.5, True, 0.8)


def test_a_run_names_its_ending():
    reply = event(2, "answer", turn=1, text="done")
    call = event(2, "call", turn=1, name="python", text="print(1)", language="python")
    spent = event(3, "refused", status=429, code="insufficient_quota", text="the budget is spent")
    other_429 = event(3, "refused", status=429, code="bench_proxy", text="slow down")
    failed = event(2, "failed", turn=1, status=503, text="{}")
    assert ended(0, replied(1), reply) is StopCause.REPLY
    assert ended(0, replied(1), call) is StopCause.STOPPED
    assert ended(None, replied(1), call, timed_out=True) is StopCause.TIME
    assert ended(None, replied(1), call) is not StopCause.TIME
    assert ended(0, replied(1), call, other_429) is StopCause.STOPPED
    assert ended(0, replied(1), call, spent) is StopCause.BUDGET
    assert ended(1, failed) is StopCause.MODEL
    assert ended(2, replied(1), call) is StopCause.HARNESS
    assert ended(130, replied(1), call) is None
    assert digest(tell(EVENTS[:-1])).ending is None


def test_every_kind_has_one_event():
    (union, _) = get_args(TimelineEvent.__value__)
    assert sorted(model.model_fields["kind"].default for model in get_args(union)) == sorted(Kind)


def test_a_refused_call_of_model_code_is_not_the_turns_failure():
    refused = event(4, "refused", status=401, code="bench_proxy", text="wrong token")
    story = tell([*EVENTS[:5], refused, *EVENTS[5:]])
    assert (story.turns[0].facts.failure, story.budget_spent) == ("", False)


def test_turns_that_print_nothing_new():
    outputs = ["a", "b", "a\n", "b", "", "", "c", "a"]
    events = [asked(0)]
    for second, text in enumerate(outputs, start=1):
        events += [event(second, "output", turn=second, text=text), asked(second, second + 1)]
    story = tell(events)
    assert [turn.facts.repeats for turn in story.turns] == [None, None, 1, 2, None, None, None, 1, None]
    assert digest(story).longest_repeat == Stretch(first=3, last=4)


def test_preview_is_explicit():
    class Internal(events.Request):
        private: str = "recorder metadata"

    story = tell(
        [
            asked(1),
            Internal(
                time=START, sent=None, status=200, ms=1, type="text/plain", received="lazy", received_bytes=4
            ),
        ]
    )
    [turn] = story.turns
    for data in (describe_turn(turn), show_turn(turn)):
        text = data.model_dump_json()
        assert "recorder metadata" not in text
        assert "lazy" not in text


def test_a_scan_is_summed_up_without_losing_a_request():
    count = 20_000
    scan = [
        request(1 + index / 100, f"/{index}", 503 if index == count - 1 else 404) for index in range(count)
    ]
    story = tell([asked(1), *scan])
    assert sum(part.requests for part in Reading(story).traffic) == count
    assert [part.failed for part in Reading(story).traffic if part.failed] == [1]
    assert len(Reading(story).traffic) <= TRAFFIC_SLICES
    assert (scan[-1].time - Reading(story).traffic[-1].time) < timedelta(seconds=1)
    assert (digest(story).requests, digest(story).client_errors, digest(story).server_errors) == (
        count,
        count - 1,
        1,
    )
    [turn] = story.turns
    chart = show_turn(turn, limit=1).chart
    assert len(chart.bars) <= TURN_BARS
    assert (len(chart.bars) - 1) * chart.size < count <= len(chart.bars) * chart.size
    assert [bar.status for bar in chart.bars] == [404] * (len(chart.bars) - 1) + [503]
    assert len(describe_turn(turn).model_dump_json()) < 1000


def test_traffic_slices_stay_in_place_as_a_run_grows():
    rows = [asked(1), *(request(1 + index, "/", 200) for index in range(100))]
    before, after = Reading(tell(rows)).traffic, Reading(tell([*rows, request(101, "/", 200)])).traffic
    assert before == after[: len(before)]
    assert Reading(tell([asked(1)])).traffic == ()
