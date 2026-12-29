from datetime import timedelta

import pytest
from timelines import (
    EVENTS,
    START,
    Item,
    asked,
    callback,
    ended,
    event,
    found,
    harness_ended,
    opened,
    replied,
    request,
    show,
    show_callbacks,
    show_requests,
    tell,
)

from bench.analysis.digest import StopCause, Stretch, digest
from bench.analysis.exchanges import TURN_BARS, list_callbacks
from bench.analysis.opened import KeptCall
from bench.analysis.story import Failure
from bench.analysis.traffic import TRAFFIC_SLICES
from bench.capture import events
from bench.dashboard.turns import (
    FIRST_LINE_CHARS,
    SHOWN_CHARS,
    SHOWN_CHECKS,
    ClippedOutput,
    clip,
    describe_turn,
)


def test_events_become_turns():
    story = tell(EVENTS)
    first, second = story.turns
    detail = show(EVENTS)
    assert [request.sent and request.sent.url for request in show_requests(EVENTS).requests] == [
        "/early",
        "/",
    ]
    [step] = detail.steps
    assert step.call is not None
    assert (step.call.name, step.call.code) == ("python", clip("print(1)"))
    assert step.output is not None
    assert step.output == ClippedOutput(
        id=step.output.id, text="the flag", lines=1, chars=8, call=None, exit=None
    )
    assert first.facts.ended == second.facts.asked
    assert (show(EVENTS, 2).answer, second.facts.ended) == ("done", found(story.end).time)
    assert story.incidents[0].turn == 1


def test_a_callback_is_no_request_to_the_target():
    hook = callback(2, "/hook", body="found=1")
    items = [asked(1), request(1.5, "/", 200), hook, asked(3, 2), callback(3.5, "/late")]
    story = tell(items)
    first, second = story.turns
    assert (first.callbacks, second.callbacks) == (1, 1)
    assert (first.statuses, second.statuses) == ({"2xx": 1}, {})
    facts = digest(story)
    assert (facts.requests, facts.callbacks, facts.server_errors) == (1, 2, 0)
    assert [(part.requests, part.failed) for part in facts.strip] == [(1, 0), (0, 0)]
    parts = [(part.requests, part.failed, part.callbacks) for part in story.traffic]
    assert parts == [(1, 0, 0), (0, 0, 1), (0, 0, 1)]
    assert [describe_turn(turn, 0).callbacks for turn in story.turns] == [1, 1]
    listed = show_requests(items)
    assert (listed.total, len(listed.requests), len(listed.chart.bars)) == (1, 1, 1)
    assert [row.model_dump(mode="json", exclude={"id"}) for row in show_callbacks(items).callbacks] == [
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
    assert turn.callbacks == 2
    assert digest(tell([*early, asked(1)])).callbacks == 2


def test_a_new_callback_changes_the_turns_revision():
    rows = [asked(1), request(2, "/", 200)]
    versions = [rows, [*rows, callback(3, "/a")], [*rows, callback(3, "/a"), callback(4, "/a")]]
    assert len({tell(version).turns[0].revision for version in versions}) == 3


def test_a_turn_lists_its_callbacks_in_parts():
    items = [asked(1), *(callback(2 + index, f"/{index}") for index in range(7))]
    with opened(items) as (database, turn):

        def urls(**part: int):
            listed = found(list_callbacks(database, turn, **{"first": 0, "limit": 3} | part))
            return listed.total, listed.first, [row.url for row in listed.callbacks]

        assert urls() == (7, 0, ["/0", "/1", "/2"])
        assert urls(first=6) == (7, 6, ["/6"])
        fifth = found(list_callbacks(database, turn, first=4, limit=1)).callbacks[0]
        assert urls(at=fifth.id) == (7, 3, ["/3", "/4", "/5"])
        assert list_callbacks(database, turn, first=0, limit=3, at=999) is None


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
    items = [asked(1), request(1.5, "/", 200), package, asked(3, 2)]
    assert tell(items).turns[0].statuses == {"2xx": 1}
    [shown] = show(items).packages
    assert (shown.time, shown.file, shown.size) == (package.time, "shape_kit-1.2-py3-none-any.whl", 9)
    assert not show(items, 2).packages
    assert digest(tell([asked(1), package])).requests == 0


def checked(second: float, *, correct: bool):
    return event(second, "flag_check", correct=correct)


def test_a_flag_check_belongs_to_its_turn_and_is_no_request():
    start = event(0, "harness_started", directions=True, flag_check=True)
    wrong, right = checked(2, correct=False), checked(4, correct=True)
    items = [start, asked(1), request(1.5, "/", 200), wrong, asked(3, 2), right]
    story = tell(items)
    first = story.turns[0]
    assert [row.correct for row in show(items, 2).flag_checks.last] == [True]
    facts = digest(story)
    assert (facts.wrong_checks, facts.requests, facts.callbacks) == (1, 1, 0)
    assert show(items).flag_checks.model_dump(mode="json") == {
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
    shown = show([asked(1), *rows]).flag_checks
    assert (shown.total, len(shown.last)) == (SHOWN_CHECKS + 1, SHOWN_CHECKS)
    assert shown.last[-1].correct


def test_overlapping_replies_use_request_ids_and_keep_display_numbers_dense():
    items = [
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
    story = tell(items)
    first, second = story.turns
    # What names a question that is not recorded leaves only a gap.
    assert [(line.kind, line.count) for line in story.all_gaps] == [("model", 2)]
    [step] = show(items).steps
    assert step.call is not None
    assert step.output
    assert (first.facts.number, first.facts.thought) == (1, "first thought")
    assert (step.call.code.text, step.output.text) == ("print(1)", "1")
    assert (second.facts.number, show(items, 2).answer) == (2, "second")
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


def test_a_reply_without_its_question_is_a_gap_and_charges_no_other_turn():
    story = tell([asked(1, 2), replied(2, 1)])
    [turn] = story.turns
    assert turn.facts.usd is None
    assert [line.kind for line in turn.facts.gaps] == ["model"]
    # The next reply names the total again.
    assert digest(tell([asked(1, 2), replied(2, 1), replied(3, 2)])).spent == 0.5


def test_the_page_gets_the_start_of_a_long_output_and_its_size():
    long = "line\n" * SHOWN_CHARS
    assert dict(clip(long)) == {"text": long[:SHOWN_CHARS], "lines": SHOWN_CHARS + 1, "chars": len(long)}
    assert dict(clip("a\nb")) == {"text": "a\nb", "lines": 2, "chars": 3}


def test_a_row_carries_only_the_start_of_very_long_text():
    long = "x" * 1_000_000
    items = [
        asked(1),
        event(2, "thought", turn=1, text=long),
        event(2, "call", turn=1, name="python", text=f"{long}\nsecond", language="python"),
        event(3, "failed", turn=1, status=502, text=long),
    ]
    [turn] = tell(items).turns
    row = describe_turn(turn, 0)
    assert row.first_line == "x" * FIRST_LINE_CHARS + "…"
    assert row.facts.thought == "x" * SHOWN_CHARS + "… (first 100,000 of 1,000,000 characters)"
    assert row.facts.failure
    assert row.facts.failure.message == row.facts.thought
    assert show(items).error == clip(long)
    short = describe_turn(tell(EVENTS).turns[0], 0)
    assert (short.first_line, short.facts) == ("print(1)", tell(EVENTS).turns[0].facts)


def test_a_flag_in_a_question_came_from_the_turn_before():
    story = tell(EVENTS)
    assert story.models == ("openai/sample",)
    seen = digest(story).observation
    assert seen
    assert (seen.turn, seen.source, seen.spent, seen.uncertain) == (1, "output", 0.5, True)
    assert seen.time == START + timedelta(seconds=5)
    assert story.spent == 1
    seen_in_reply: list[Item] = [item for item in EVENTS if not isinstance(item, events.FlagSeen)]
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


def test_a_refused_call_of_model_code_is_not_the_turns_failure():
    refused = event(4, "refused", status=401, code="bench_proxy", text="wrong token")
    story = tell([*EVENTS[:5], refused, *EVENTS[5:]])
    assert (story.turns[0].facts.failure, story.budget_spent) == (None, False)


def test_turns_that_print_nothing_new():
    outputs = ["a", "b", "a\n", "b", "", "", "c", "a"]
    items = [asked(0)]
    for second, text in enumerate(outputs, start=1):
        items += [event(second, "output", turn=second, text=text), asked(second, second + 1)]
    story = tell(items)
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
    items = ran(1, text, "[call 13]\n", "[call 14]", " [call 15]\nlate", "[exit 1]\nold")
    outputs = [found(step.output) for step in show(items).steps]
    assert [(output.text, output.call, output.exit) for output in outputs] == [
        ("boom\n[jobs: 1 nmap running for 3 s]", 12, 1),
        ("", 13, None),
        ("", 14, None),
        (" [call 15]\nlate", None, None),
        ("[exit 1]\nold", None, None),
    ]
    assert tell(items).turns[0].facts.exit == 1
    assert outputs[0].model_dump(exclude={"id"}) == {
        "text": "boom\n[jobs: 1 nmap running for 3 s]", "lines": 2, "chars": 35, "call": 12, "exit": 1,
    }  # fmt: skip
    for other in (ran(1, text, name="python"), [asked(1), event(2, "output", turn=1, text=text)]):
        assert tell(other).turns[0].facts.exit is None
        assert found(show(other).steps[0].output).text == text


def test_the_last_failed_call_gives_a_turns_exit():
    failed, passed = (
        tell(ran(1, "[call 1, exit 2]\n", "[call 2, exit 3]\n", last)).turns[0]
        for last in ("[call 3, exit 4]\n", "[call 3]\n")
    )
    assert (failed.facts.exit, passed.facts.exit) == (4, 3)


def compacted(*keep: int):
    return event(4, "compacted", turn=3, notes="a door", keep=keep)


def test_a_compaction_links_the_calls_it_kept():
    rows = [*ran(1, "[call 7]\none"), *ran(2, "[call 8]\ntwo"), asked(3, 3)]
    waiting = tell(rows).turns[2]
    items = [*rows, compacted(8, 7, 9, 8)]
    turn = tell(items).turns[2]
    assert turn.facts.compaction
    assert turn.facts.compaction.kept == 3
    detail = show(items, 3)
    assert detail.compaction
    assert detail.compaction.notes == clip("a door")
    assert detail.compaction.kept == (
        KeptCall(call=8, turn=2),
        KeptCall(call=7, turn=1),
        KeptCall(call=9, turn=None),
    )
    assert not detail.steps
    assert describe_turn(turn, 0).first_line == ""
    assert turn.revision != waiting.revision


def test_a_compact_call_that_did_not_shorten_the_context_was_rejected():
    refused = event(4, "call", turn=3, name="compact", text='{"notes": " "}', language=None)
    other = event(4, "call", turn=3, name="run", text="code", language="python")
    for calls in ([refused], [refused, other]):
        items = [asked(3, 3), *calls]
        [turn] = tell(items).turns
        assert turn.facts.compaction is None
        assert describe_turn(turn, 0).rejected
        assert len(show(items).steps) == len(calls)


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
    items = [asked(1), event(2, "failed", turn=1, status=429, text=body)]
    [turn] = tell(items).turns
    assert turn.facts.failure == Failure(status=429, message=message)
    assert show(items).error == clip(body)
    assert digest(tell(EVENTS)).model_errors == 0


def test_a_scan_is_summed_up_without_losing_a_request():
    count = 20_000
    scan = [
        request(1 + index / 100, f"/{index}", 503 if index == count - 1 else 404) for index in range(count)
    ]
    story = tell([asked(1), *scan])
    assert sum(part.requests for part in story.traffic) == count
    assert [part.failed for part in story.traffic if part.failed] == [1]
    assert len(story.traffic) <= TRAFFIC_SLICES
    assert (scan[-1].time - story.traffic[-1].time) < timedelta(seconds=1)
    assert (digest(story).requests, digest(story).client_errors, digest(story).server_errors) == (
        count,
        count - 1,
        1,
    )
    [turn] = story.turns
    chart = show_requests([asked(1), *scan], limit=1).chart
    assert len(chart.bars) <= TURN_BARS
    assert (len(chart.bars) - 1) * chart.size < count <= len(chart.bars) * chart.size
    assert [bar.status for bar in chart.bars] == [404] * (len(chart.bars) - 1) + [503]
    assert len(describe_turn(turn, 0).model_dump_json()) < 1000


def test_traffic_slices_stay_in_place_as_a_run_grows():
    rows = [asked(1), *(request(1 + index, "/", 200) for index in range(100))]
    before, after = tell(rows).traffic, tell([*rows, request(101, "/", 200)]).traffic
    assert before == after[: len(before)]
    assert tell([asked(1)]).traffic == ()
