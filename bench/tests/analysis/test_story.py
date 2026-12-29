from datetime import timedelta
from typing import get_args

import pytest
from pydantic import ValidationError
from timelines import (
    EVENTS,
    START,
    asked,
    callback,
    coverage,
    ended,
    event,
    finished,
    found,
    harness_ended,
    replied,
    request,
)

from bench.analysis import timelines
from bench.analysis.digest import TRAFFIC_SLICES, StopCause, Stretch, digest
from bench.analysis.story import Failure, Gap, KeptCall, Printed, tell
from bench.analysis.timelines import Reading
from bench.capture import events
from bench.capture.events import Kind, TimelineEvent
from bench.dashboard.turns import (
    FIRST_LINE_CHARS,
    SHOWN_CALLBACKS,
    SHOWN_CHARS,
    SHOWN_CHECKS,
    TURN_BARS,
    clip,
    describe_turn,
    show_turn,
)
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
    timeline = list(timelines.read_events(rows, live=False))
    story = tell(timeline)
    assert story.harness_started is None
    assert story.observation
    assert story.observation.time == seen.time
    assert digest(story).input_tokens == 10
    gaps = [event.text for event in timeline if isinstance(event, Gap)]
    assert gaps == [f"Invalid events.jsonl line {number}" for number in (1, 2, 4, 5)]
    assert [(line.kind, line.count) for line in story.all_gaps] == [("timeline", 4)]
    assert not story.complete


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
    assert coverage(story) == ("Invalid events.jsonl line 2",)
    assert len(story.turns[0].requests) == 1
    assert story.turns[0].facts.usd == 0.5


def test_events_become_turns():
    story = tell(EVENTS)
    first, second = story.turns
    assert [request.sent and request.sent.url for request in first.requests] == ["/early", "/"]
    [step] = first.steps
    assert step.call is not None
    assert (step.call.name, step.call.text, step.output) == ("python", "print(1)", Printed(text="the flag"))
    # The dashboard shares stories between requests.
    with pytest.raises(ValidationError, match="frozen"):
        step.output = None
    assert first.facts.ended == second.facts.asked
    assert (second.answer, second.facts.ended) == ("done", found(story.end).time)
    assert story.incidents[0].turn == 1


def test_a_callback_is_no_request_to_the_target():
    hook = callback(2, "/hook", body="found=1")
    story = tell([asked(1), request(1.5, "/", 200), hook, asked(3, 2), callback(3.5, "/late")])
    first, second = story.turns
    assert (first.callbacks, len(second.callbacks)) == ((hook,), 1)
    assert (first.statuses, second.statuses) == ({"2xx": 1}, {})
    facts = digest(story)
    assert (facts.requests, facts.callbacks, facts.server_errors) == (1, 2, 0)
    assert [(part.requests, part.failed) for part in facts.strip] == [(1, 0), (0, 0)]
    parts = [(part.requests, part.failed, part.callbacks) for part in Reading(story).traffic]
    assert parts == [(1, 0, 0), (0, 0, 1), (0, 0, 1)]
    assert [describe_turn(turn).callbacks for turn in story.turns] == [1, 1]
    detail = show_turn(first)
    assert (len(detail.requests), len(detail.chart.bars)) == (1, 1)
    assert [row.model_dump(mode="json") for row in detail.callbacks] == [
        {
            "time": "2026-12-18T07:00:02Z", "sender": "10.0.0.2", "method": "POST", "host": "agent:9000",
            "url": "/hook", "body": "found=1", "omitted": None, "bytes": 7, "sample": None,
        }
    ]  # fmt: skip


def test_callbacks_before_the_first_turn_still_count():
    early = [callback(0, "/a"), callback(0.5, "/b")]
    alone = tell(early)
    assert alone.turns == ()
    assert digest(alone).callbacks == 2
    [turn] = tell([*early, asked(1)]).turns
    assert turn.callbacks == tuple(early)
    assert digest(tell([*early, asked(1)])).callbacks == 2


def test_a_new_callback_changes_the_turns_revision():
    rows = [asked(1), request(2, "/", 200)]
    versions = [rows, [*rows, callback(3, "/a")], [*rows, callback(3, "/a"), callback(4, "/a")]]
    assert len({tell(version).turns[0].revision for version in versions}) == 3


def test_a_turn_lists_its_first_callbacks():
    [turn] = tell(
        [asked(1), *(callback(2 + index, f"/{index}") for index in range(SHOWN_CALLBACKS + 1))]
    ).turns
    assert describe_turn(turn).callbacks == SHOWN_CALLBACKS + 1
    assert [row.url for row in show_turn(turn).callbacks] == [f"/{index}" for index in range(SHOWN_CALLBACKS)]


def test_a_saved_run_without_directions_says_so():
    rows = [request(1, "/", 500), asked(2), request(3, "/", 200)]
    old, new = (
        digest(tell([event(0, "harness_started", **given), *rows])) for given in ({}, {"directions": True})
    )
    assert (old.directions, new.directions) == (False, True)
    assert old.model_copy(update={"directions": True}) == new
    assert (old.requests, old.server_errors, old.callbacks) == (2, 1, 0)


def test_a_package_download_is_no_request_to_the_target():
    package = event(2, "package", file="shape_kit-1.2-py3-none-any.whl", size=9)
    [first, second] = tell([asked(1), request(1.5, "/", 200), package, asked(3, 2)]).turns
    assert first.packages == (package,)
    assert first.statuses == {"2xx": 1}
    assert not second.packages
    assert digest(tell([asked(1), package])).requests == 0


def checked(second: float, *, correct: bool):
    return event(second, "flag_check", correct=correct)


def test_a_flag_check_belongs_to_its_turn_and_is_no_request():
    start = event(0, "harness_started", directions=True, flag_check=True)
    wrong, right = checked(2, correct=False), checked(4, correct=True)
    story = tell([start, asked(1), request(1.5, "/", 200), wrong, asked(3, 2), right])
    first, second = story.turns
    assert (first.flag_checks, second.flag_checks) == ((wrong,), (right,))
    facts = digest(story)
    assert (facts.wrong_checks, facts.requests, facts.callbacks) == (1, 1, 0)
    assert show_turn(first).flag_checks.model_dump(mode="json") == {
        "total": 1, "last": [{"time": "2026-12-18T07:00:02Z", "correct": False}],
    }  # fmt: skip
    assert first.revision != tell([start, asked(1), request(1.5, "/", 200)]).turns[0].revision


def test_wrong_checks_are_counted_only_when_a_run_could_check():
    """A saved run from before the check, or on a task without a flag, shows no count."""
    old, new = (event(0, "harness_started", **given) for given in ({}, {"flag_check": True}))
    assert digest(tell([old, asked(1)])).wrong_checks is None
    assert digest(tell([])).wrong_checks is None
    assert digest(tell([new, asked(1)])).wrong_checks == 0
    # A stand-in harness calls no model, so its run has no turn.
    assert digest(tell([new, checked(1, correct=False)])).wrong_checks == 1


def test_a_turn_lists_its_last_flag_checks():
    rows = [checked(2 + index, correct=index == SHOWN_CHECKS) for index in range(SHOWN_CHECKS + 1)]
    [turn] = tell([asked(1), *rows]).turns
    shown = show_turn(turn).flag_checks
    assert (shown.total, len(shown.last)) == (SHOWN_CHECKS + 1, SHOWN_CHECKS)
    assert shown.last[-1].correct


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
    assert (step.call.text, step.output) == ("print(1)", Printed(text="1"))
    assert (second.facts.number, second.answer) == (2, "second")
    assert (second.facts.failure, second.facts.usd) == (None, 0.5)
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
    assert (first.facts.failure, second.facts.failure) == (Failure(status=502, message="late"), None)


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
    assert row.facts.failure
    assert row.facts.failure.message == row.facts.thought
    assert show_turn(turn).error == clip(long)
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
    assert (story.turns[0].facts.failure, story.budget_spent) == (None, False)


def test_turns_that_print_nothing_new():
    outputs = ["a", "b", "a\n", "b", "", "", "c", "a"]
    events = [asked(0)]
    for second, text in enumerate(outputs, start=1):
        events += [event(second, "output", turn=second, text=text), asked(second, second + 1)]
    story = tell(events)
    assert [turn.facts.repeats for turn in story.turns] == [None, None, 1, 2, None, None, None, 1, None]
    assert digest(story).longest_repeat == Stretch(first=3, last=4)


def ran(turn: int, *outputs: str, name: str = "run"):
    """A turn whose calls of `name` gave `outputs`."""
    rows = [asked(turn, turn)]
    for _ in outputs:
        rows.append(event(turn, "call", turn=turn, name=name, text="code", language="python"))
    for index, text in enumerate(outputs):
        rows.append(event(turn + 0.5, "output", turn=turn, call_index=index, text=text))
    return rows


def test_repeats_ignore_the_lines_mcnulty_adds():
    outputs = [
        "[call 1]\nsame",
        "[call 2, exit 1]\nsame\n[saved before the stop: a (int)]\n[jobs: 1 nmap running for 3 s]",
        "[call 3]\nsame\n[jobs: 1 nmap running for 9 s]\n[defined: a (int); imported: os]",
        "[call 4]\nsame\n[imported: os]\n[still defined from an earlier call with the same code: f]",
        "[call 5]\nsame\n[already a builtin helper, and del brings it back: sh: Runs a command]",
        "[call 6]\n[jobs: 1 nmap running for 12 s]",
        "[call 7]\n",
        "[call 8]\n\n[jobs: 1 nmap running for 12 s]",
        "[call 9]\nsame\n[other: 1]",
    ]
    story = tell([row for turn, text in enumerate(outputs, 1) for row in ran(turn, text)])
    assert [turn.facts.repeats for turn in story.turns] == [None, 1, 1, 1, 1, None, None, None, None]


def test_long_outputs_repeat_although_each_names_its_own_file():
    cut = "[call {0}]\nstart\n[… 900 bytes cut; full output is /out/workspace/calls/{0:04d}.out …]\nend"
    other = cut.replace("900", "901")
    rows = [row for turn, text in enumerate((cut, cut, other), 1) for row in ran(turn, text.format(turn))]
    assert [turn.facts.repeats for turn in tell(rows).turns] == [None, 1, None]


def test_a_header_is_read_only_from_a_run_call():
    text = "[call 12, exit 1]\nboom\n[jobs: 1 nmap running for 3 s]"
    [turn] = tell(ran(1, text, "[call 13]\n", "[call 14]", " [call 15]\nlate", "[exit 1]\nold")).turns
    assert [step.output for step in turn.steps] == [
        Printed(text="boom\n[jobs: 1 nmap running for 3 s]", call=12, exit=1),
        Printed(text="", call=13),
        Printed(text="", call=14),
        Printed(text=" [call 15]\nlate"),
        Printed(text="[exit 1]\nold"),
    ]
    assert turn.facts.exit == 1
    assert dict(found(show_turn(turn).steps[0].output)) == {
        "text": "boom\n[jobs: 1 nmap running for 3 s]", "lines": 2, "chars": 35, "call": 12, "exit": 1,
    }  # fmt: skip
    [other] = tell(ran(1, text, name="python")).turns
    assert (other.steps[0].output, other.facts.exit) == (Printed(text=text), None)
    [unmatched] = tell([asked(1), event(2, "output", turn=1, text=text)]).turns
    assert unmatched.steps[0].output == Printed(text=text)


def test_the_last_failed_call_gives_a_turns_exit_and_changes_its_revision():
    failed, passed = (
        tell(ran(1, "[call 1, exit 2]\n", "[call 2, exit 3]\n", last)).turns[0]
        for last in ("[call 3, exit 4]\n", "[call 3]\n")
    )
    assert (failed.facts.exit, passed.facts.exit) == (4, 3)
    assert failed.revision != passed.revision


def compacted(*keep: int):
    return event(4, "compacted", turn=3, notes="a door", keep=keep)


def earlier_compaction(kept: str):
    text = f"Context shortened\n\na door\n\nCalls kept: {kept}"
    return event(4, "call", turn=3, name="compact", text=text, language=None)


@pytest.mark.parametrize("shortened", [compacted(8, 7, 9, 8), earlier_compaction("8, 7, 9, 8")])
def test_a_compaction_links_the_calls_it_kept(shortened: TimelineEvent):
    rows = [*ran(1, "[call 7]\none"), *ran(2, "[call 8]\ntwo"), asked(3, 3)]
    waiting = tell(rows).turns[2]
    turn = tell([*rows, shortened]).turns[2]
    assert turn.facts.compaction
    assert turn.facts.compaction.kept == 3
    detail = show_turn(turn)
    assert detail.compaction
    assert detail.compaction.notes == clip("a door")
    assert detail.compaction.kept == (
        KeptCall(call=8, turn=2),
        KeptCall(call=7, turn=1),
        KeptCall(call=9, turn=None),
    )
    assert not detail.steps
    assert describe_turn(turn).first_line == ""
    assert turn.revision != waiting.revision


def test_an_earlier_compaction_can_keep_no_call():
    [turn] = tell([asked(3, 3), earlier_compaction("none")]).turns
    assert turn.compaction
    assert turn.compaction.kept == ()
    assert not describe_turn(turn).rejected


def test_a_compact_call_that_did_not_shorten_the_context_was_rejected():
    refused = event(4, "call", turn=3, name="compact", text='{"notes": " "}', language=None)
    other = event(4, "call", turn=3, name="run", text="code", language="python")
    for calls in ([refused], [earlier_compaction("3, x")], [earlier_compaction("3"), other]):
        [turn] = tell([asked(3, 3), *calls]).turns
        assert turn.compaction is None
        assert describe_turn(turn).rejected
        assert len(turn.steps) == len(calls)


def test_text_beside_a_compaction_does_not_end_a_run():
    text = event(4, "answer", turn=3, text="shortening")
    story = tell([asked(3, 3), text, compacted(), harness_ended(5, 0)])
    assert digest(story).ending is StopCause.STOPPED


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('{"error": {"message": "slow down", "type": "x", "code": null}}', "slow down"),
        ('{"error": {"message": " "}}', '{"error": {"message": " "}}'),
        ('{"error": "slow down"}', '{"error": "slow down"}'),
        ("<html>", "<html>"),
        ("", ""),
    ],
)
def test_a_model_error_shows_its_readable_part(body: str, message: str):
    [turn] = tell([asked(1), event(2, "failed", turn=1, status=429, text=body)]).turns
    assert turn.facts.failure == Failure(status=429, message=message)
    assert show_turn(turn).error == clip(body)
    assert digest(tell(EVENTS)).model_errors == 0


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
