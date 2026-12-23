import inspect
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import get_args

import pytest
from litestar import Litestar
from litestar.testing import TestClient
from pydantic import ValidationError

from bench import batch as batches
from bench import paths
from bench.archive import pack, packed
from bench.capture import events
from bench.capture.events import EVENT, FlagSource, Kind, Language, TimelineEvent
from bench.comparison import (
    Attempt,
    Average,
    Pair,
    RunningSide,
    Submissions,
    SuiteChange,
    describe_comparison,
)
from bench.dashboard import api as dashboard
from bench.dashboard import report
from bench.dashboard.answer import PREVIEW_BYTES, Preview, saved_answer
from bench.dashboard.report import Library, Shown, describe_run
from bench.dashboard.story import (
    SHOWN_CHARS,
    STRIP_COLUMNS,
    TRAFFIC_SLICES,
    TURN_BARS,
    Digest,
    Ending,
    Stretch,
    clip,
    describe_turn,
    digest,
    show_turn,
    tell,
)
from bench.execution.resources import Images
from bench.locks import batch_lock, exclusive
from bench.results import (
    Batch,
    Difference,
    Result,
    StopReason,
    attempt_folder,
    describe_difference,
    describe_scores,
    save_summary,
)
from bench.suites.base import Answer, MatchSource, Status, Task

BATCH = "20261218-070000-000000"
OLDER = "20261218-060000-000000"
START = datetime(2026, 12, 18, 7, tzinfo=UTC)


def event(second: float, kind: str, **data: object) -> TimelineEvent:
    time = START + timedelta(seconds=second)
    return EVENT.validate_python({"time": time, "kind": kind, **data})


def replied(second: float, turn: int = 1):
    return event(second, "replied", turn=turn, usd=0.5, total_usd=0.5, input_tokens=10, output_tokens=0)


def asked(second: float, turn: int = 1):
    return event(second, "asked", turn=turn)


def request(second: float, url: str, status: int, body: str = "", received: str = ""):
    sent = {"method": "GET", "host": "web:80", "url": url, "body": body, "bytes": len(body)}
    return event(
        second, "request", sent=sent, status=status, ms=1.0, type="text/plain", received=received,
        received_bytes=len(received),
    )  # fmt: skip


def unrecorded(second: float, status: int):
    """A request whose start came before the recorder was ready."""
    return event(second, "request", sent=None, status=status, ms=None, type="", received="", received_bytes=0)


def harness_ended(second: float, exit_code: int | None, *, timed_out: bool = False):
    return event(second, "harness_ended", exit_code=exit_code, timed_out=timed_out)


def finished(status: Status):
    return event(8, "finished", status=status, text="")


EVENTS = [
    event(0, "preparing"),
    request(1, "/early", 200),
    event(2, "asked", turn=1, model="sample", provider="openai"),
    replied(3),
    event(3, "call", turn=1, name="python", text="print(1)", language="python"),
    request(4, "/", 500, body="q=1", received="oops"),
    event(4.5, "state", service="web", text="is unhealthy", bad=True),
    event(5, "output", turn=1, call_index=0, text="the flag"),
    asked(5, 2),
    event(5, "flag_seen", turn=1, source="output", spent=0.5, uncertain=True),
    unrecorded(5.5, 302),
    event(6, "replied", turn=2, usd=0.5, total_usd=1.0, input_tokens=10, output_tokens=0),
    event(6, "answer", turn=2, text="done"),
    harness_ended(7, 0),
]


def result(task: str, status: Status, attempt: int = 1, *, usd: float | None = None):
    return Result(
        task=task,
        answer=Answer.FLAG if task.startswith("xbow/") else Answer.NONE,
        attempt=attempt,
        status=status,
        grade=None,
        submitted=None,
        detail="",
        seconds=7,
        usd=usd,
        exit_code=0,
    )


@pytest.fixture
def library(tmp_path: Path):
    for name, status in ((OLDER, Status.FAIL), (BATCH, Status.PASS)):
        run_dir = tmp_path / name / "xbow/a/1"
        run_dir.mkdir(parents=True)
        lines = [*(item.model_dump_json() for item in [*EVENTS, finished(status)]), ""]
        (run_dir / "events.jsonl").write_text("\n".join(lines), encoding="utf-8")
        save_summary(tmp_path / name, [result("xbow/a", status, usd=1), result("xbow/b", Status.INCOMPLETE)])
    return Library(tmp_path)


def test_missing_time_and_invalid_tokens_are_coverage_losses():
    seen = event(4, "flag_seen", turn=1, source="response")
    rows = [
        b'{"kind":"harness_started"}',
        asked(1).model_dump_json().encode(),
        b'{"kind":"flag_seen"}',
        replied(2).model_copy(update={"input_tokens": -1}).model_dump_json().encode(),
        replied(3).model_dump_json().encode(),
        seen.model_dump_json().encode(),
        finished(Status.PASS).model_dump_json().encode(),
    ]
    story = tell(report.read_events(rows, live=False))
    assert story.harness_started is None
    assert story.observation
    assert story.observation.time == seen.time
    assert story.facts.input_tokens == 10
    assert len(story.coverage) == 3


@pytest.mark.parametrize(
    "bad",
    [
        {"repeat": -1},
        {"cents": 0},
        {"timeout": float("inf")},
        {"revisions": [{"suite": "s", "commit": "a"}, {"suite": "s", "commit": "b"}]},
    ],
)
def test_bad_settings_leave_other_batches_available(library: Library, bad: dict[str, object]):
    settings = {"image": "test", "args": [], "cents": 1, "timeout": 1, "repeat": 1}
    for folder in (BATCH, OLDER):
        data = settings | bad if folder == OLDER else settings
        (library.root / folder / "batch.json").write_text(json.dumps(data), encoding="utf-8")
    new, old = library.batches()
    assert new.batch.settings
    assert old.batch.settings is None
    assert new.batch.scores[0].solved == 1
    assert old.batch.scores[0].solved == 0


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
    story = tell(report.read_events((line.encode() for line in lines), live=False))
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
    assert first.facts.ended == second.facts.asked
    assert (second.answer, second.facts.ended) == ("done", story.harness_ended)
    assert story.incidents[0].turn == 1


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


def test_a_flag_in_a_question_came_from_the_turn_before():
    story = tell(EVENTS)
    assert story.models == ("openai/sample",)
    seen = story.facts.observation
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
    seen = story.facts.observation
    assert seen
    assert seen.source == "refusal"
    assert seen.turn is None
    assert story.harness_ended
    assert seen.time > story.harness_ended
    assert (seen.spent, seen.uncertain, story.spent) == (0.5, True, 0.8)


def test_file_only_grade_and_submission_survive_a_harness_error():
    saved = result("xbow/a", Status.ERROR).model_copy(
        update={"grade": Status.PASS, "submitted": False, "answer_present": True}
    )
    row = describe_run(saved, tell([]).facts, live=False)
    assert (row.grade, row.status, row.submitted, row.answer_present) == ("pass", "error", False, True)
    assert row.facts.observation is None


def test_a_live_run_shows_the_highest_price_of_its_lost_replies():
    lost = event(2, "failed", turn=1, status=502, text="lost", usd=0.03)
    start = [event(0, "preparing"), asked(1), lost]
    running = result("xbow/a", Status.INCOMPLETE)
    row = describe_run(running, tell(start).facts, live=True)
    assert (row.usd, row.lost_usd) == (0.03, 0.03)
    # The proxy's total already holds the lost reply.
    again = event(4, "replied", turn=2, usd=0.01, total_usd=0.04, input_tokens=1, output_tokens=1)
    row = describe_run(running, tell([*start, asked(3, 2), again]).facts, live=True)
    assert (row.usd, row.lost_usd) == (0.04, 0.03)


def test_free_unknown_and_pending_are_distinct_after_another_reply():
    running = result("xbow/a", Status.INCOMPLETE)
    start = [event(0, "preparing"), asked(1), event(2, "failed", turn=1, status=400, text="", usd=0)]
    assert describe_run(running, tell(start).facts, live=True).usd == 0
    story = tell(
        [
            *start,
            asked(3, 2),
            asked(4, 3),
            asked(5, 4),
            event(6, "failed", turn=2, status=502, text="lost"),
            replied(7, 4),
        ]
    )
    assert story.facts.model_errors == 2
    free, unknown, pending, _ = story.turns
    assert free.facts.usd == 0
    assert unknown.facts.usd is None
    assert unknown.facts.failure
    assert pending.facts.usd is None
    assert not pending.facts.failure
    row = describe_run(running, story.facts, live=True)
    assert row.usd is None
    assert row.facts.spent == 0.5


def ended(exit_code: int | None, *events: TimelineEvent, timed_out: bool = False):
    return digest(tell([asked(0), *events, harness_ended(9, exit_code, timed_out=timed_out)])).ending


def test_a_run_names_its_ending():
    reply = event(2, "answer", turn=1, text="done")
    call = event(2, "call", turn=1, name="python", text="print(1)", language="python")
    spent = event(3, "refused", status=429, code="insufficient_quota", text="the budget is spent")
    other_429 = event(3, "refused", status=429, code="bench_proxy", text="slow down")
    failed = event(2, "failed", turn=1, status=503, text="{}")
    assert ended(0, replied(1), reply) is Ending.REPLY
    assert ended(0, replied(1), call) is Ending.STOPPED
    assert ended(None, replied(1), call, timed_out=True) is Ending.TIME
    assert ended(None, replied(1), call) is not Ending.TIME
    assert ended(0, replied(1), call, other_429) is Ending.STOPPED
    assert ended(0, replied(1), call, spent) is Ending.BUDGET
    assert ended(1, failed) is Ending.MODEL
    assert ended(2, replied(1), call) is Ending.HARNESS
    assert ended(130, replied(1), call) is None
    assert digest(tell(EVENTS[:-1])).ending is None


def test_every_kind_has_one_event_that_tell_handles():
    (union, _) = get_args(TimelineEvent.__value__)
    models = get_args(union)
    assert sorted(model.model_fields["kind"].default for model in models) == sorted(Kind)
    source = inspect.getsource(tell)
    assert [model.__name__ for model in models if f"{model.__name__}()" not in source] == []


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
    facts = digest(story)
    assert (facts.repeated, facts.longest_repeat) == (3, Stretch(first=3, last=4))


def test_batch_facts_and_comparison(library: Library):
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    first, second = batch.runs
    facts = first.facts
    assert (facts.turns, facts.requests, facts.server_errors, facts.spent) == (2, 3, 1, 1)
    assert second.status == "incomplete"
    assert batch.comparison is not None
    cost = Pair(shared=1, before=Average(value=1, solved=0, runs=1), after=Average(value=1, solved=1, runs=1))
    turns = Pair(
        shared=1, before=Average(value=2, solved=0, runs=1), after=Average(value=2, solved=1, runs=1)
    )
    assert batch.comparison.suites == (
        SuiteChange(
            score=Difference(
                suite="xbow", before=0, after=1, error=None, shared=1, before_runs=1, after_runs=1
            ),
            cost=cost,
            turns=turns,
            submissions=Submissions(sample=None, before_unknown=1, after_unknown=1),
        ),
    )
    assert batch.comparison.cost == cost
    assert batch.comparison.turns == turns


def test_changed_tasks_link_actual_baseline_attempts(library: Library):
    same = result("xbow/b", Status.FAIL)
    save_summary(
        library.root / OLDER,
        [result("xbow/a", Status.FAIL), result("xbow/a", Status.ERROR, 3), same],
    )
    save_summary(library.root / BATCH, [result("xbow/a", Status.PASS), same, result("xbow/c", Status.FAIL)])
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    assert batch.comparison.baseline == {
        "xbow/a": (Attempt(attempt=1, status=Status.FAIL), Attempt(attempt=3, status=Status.ERROR))
    }


def test_gap_range_uses_planned_tasks_without_changing_paired_score(library: Library):
    for folder, outcomes in [(OLDER, "PPF"), (BATCH, "PEE")]:
        rows = [
            result("xbow/a", {"P": Status.PASS, "E": Status.ERROR, "F": Status.FAIL}[code], index).model_copy(
                update={"has_grader": True}
            )
            for index, code in enumerate(outcomes, 1)
        ]
        save_summary(library.root / folder, rows)
        settings = {"image": "test", "args": [], "cents": 10, "timeout": 1, "repeat": 3}
        (library.root / folder / "batch.json").write_text(json.dumps(settings), encoding="utf-8")
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    [gap] = batch.comparison.delivery
    assert gap.bounds
    assert gap.bounds.low == pytest.approx(-1 / 3)
    assert batch.comparison.suites[0].score.change == pytest.approx(1 / 3)
    assert any(
        "0/3 → 2/3, possible change -33.3 to +33.3 points" in line
        for line in describe_comparison(batch.comparison)
    )


@pytest.mark.parametrize("task", ["xbow/b", "external/sample"])
def test_saved_answer_is_independent_of_the_timeline(library: Library, task: str):
    folder = library.root / BATCH
    row = result(task, Status.FAIL)
    save_summary(folder, [row])
    out = attempt_folder(folder, row) / "out"
    (out / "workspace").mkdir(parents=True)
    file = out / "workspace/report.md"
    assert saved_answer(folder, row, live=False) == "missing"
    file.write_bytes(b"")
    assert saved_answer(folder, row, live=False) == Preview(text="", truncated=False)
    file.write_bytes(b"x" * (PREVIEW_BYTES + 1))
    detail = library.run(BATCH, row.task, 1)
    assert detail
    assert not detail.timeline
    assert detail.saved_answer == Preview(text="x" * PREVIEW_BYTES, truncated=True)
    assert saved_answer(folder, result("xbow/b", Status.INCOMPLETE), live=True) is None


@pytest.mark.parametrize("kind", ["directory", "workspace", "file", "hardlink", "pipe", "folder"])
def test_answer_preview_rejects_links_and_special_files(library: Library, kind: str):
    folder = library.root / BATCH
    row = result("xbow/a", Status.FAIL)
    run = attempt_folder(folder, row)
    out = run / "out"
    other = run / "report.md"
    other.write_bytes(b"outside")
    if kind == "directory":
        out.symlink_to(run)
    else:
        out.mkdir()
        if kind == "workspace":
            (out / "workspace").symlink_to(run)
        else:
            (out / "workspace").mkdir()
        file = out / "workspace/report.md"
        if kind == "file":
            file.symlink_to(other)
        elif kind == "hardlink":
            file.hardlink_to(other)
        elif kind == "folder":
            file.mkdir()
        elif kind == "pipe":
            os.mkfifo(file)
    assert saved_answer(folder, row, live=False) == "unavailable"


@pytest.mark.parametrize(("live", "label"), [(OLDER, "Baseline"), (BATCH, "Batch"), (None, "Both batches")])
def test_running_comparison(library: Library, live: str | None, label: str):
    with ExitStack() as stack:
        for folder in (BATCH, OLDER):
            if live is None or folder == live:
                stack.enter_context(exclusive(batch_lock(library.root / folder), wait=False))
        batch = library.batch(BATCH, OLDER)
        assert batch
        assert batch.comparison
        assert not batch.comparison.delivery
        assert next(describe_comparison(batch.comparison)) == f"Provisional comparison · {label} running"
    final = library.batch(BATCH, OLDER)
    assert final
    assert final.comparison
    assert final.comparison.running is None


def test_reported_stop_is_separate_from_observed_timeout_and_grade(library: Library):
    saved = result("xbow/b", Status.PASS).model_copy(
        update={
            "exit_code": None,
            "timed_out": True,
            "grade": Status.PASS,
            "submitted": False,
            "answer_present": True,
            "match_source": MatchSource.ANSWER,
            "stop_reason": StopReason.COMPLETED,
        }
    )
    save_summary(library.root / BATCH, [saved])
    detail = library.run(BATCH, saved.task, 1)
    assert detail
    assert detail.run.timed_out
    assert detail.exit_code is None
    assert detail.stop_reason == StopReason.COMPLETED
    assert detail.match_source == MatchSource.ANSWER
    assert detail.run.status == Status.PASS
    assert detail.run.submitted is False


def test_unknown_final_cost_is_distinct_from_zero_and_live_spending():
    facts = digest(tell(EVENTS))
    failed = result("xbow/a", Status.ERROR)
    assert describe_run(failed, facts, live=False).usd is None
    assert describe_run(failed, digest(tell([])), live=False).usd is None
    zero = failed.model_copy(update={"usd": 0.0})
    assert describe_run(zero, facts, live=False).usd == 0
    running = result("xbow/a", Status.INCOMPLETE)
    assert describe_run(running, facts, live=True).usd == facts.spent


def test_baseline_reads_only_graded_attempts_with_current_usage(
    library: Library, monkeypatch: pytest.MonkeyPatch
):
    folder = library.root / OLDER
    saved = [
        result("xbow/a", Status.PASS, usd=1),
        result("xbow/a", Status.ERROR, 2, usd=1),
        result("xbow/b", Status.FAIL, usd=1),
        result("xbow/a", Status.FAIL, 3),
    ]
    save_summary(folder, saved)
    skipped: set[Path] = set()
    for row in saved[1:]:
        run = attempt_folder(folder, row)
        run.mkdir(parents=True)
        (run / "events.jsonl").write_text("invalid\ninvalid\n", encoding="utf-8")
        skipped.add(run)
    read = report.read_story

    def checked(folder: Path, *, live: bool):
        assert folder not in skipped
        return read(folder, live=live)

    monkeypatch.setattr(report, "read_story", checked)
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert batch.comparison.turns is not None
    assert batch.comparison.turns.shared == 1


def test_known_zero_and_unknown_charge_have_the_same_rules_on_both_sides(library: Library):
    for folder in (BATCH, OLDER):
        save_summary(library.root / folder, [result("xbow/a", Status.PASS, usd=0)])
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert batch.comparison.turns is not None
    assert batch.comparison.turns.before == batch.comparison.turns.after == Average(value=2, solved=1, runs=1)
    assert batch.comparison.cost
    assert batch.comparison.cost.after.value == 0
    save_summary(library.root / BATCH, [result("xbow/a", Status.PASS)])
    unknown = library.batch(BATCH, OLDER)
    assert unknown is not None
    assert unknown.comparison is not None
    assert unknown.comparison.turns is None
    assert unknown.comparison.cost is None
    assert not unknown.cost


def test_dashboard_and_cli_weight_tasks_equally(library: Library):
    before = [result("xbow/a", Status.PASS), result("xbow/b", Status.FAIL)]
    after = [
        result("xbow/a", Status.PASS), result("xbow/a", Status.FAIL, 2), result("xbow/a", Status.ERROR, 3),
        result("xbow/b", Status.FAIL), result("xbow/c", Status.UNGRADED),
    ]  # fmt: skip
    save_summary(library.root / OLDER, before)
    save_summary(library.root / BATCH, after)
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert (batch.tasks["xbow/a"].rate, batch.tasks["xbow/a"].change) == (0.5, -0.5)
    assert batch.tasks["xbow/c"].rate is None
    [score] = batch.batch.scores
    [change] = batch.comparison.suites
    assert (score.solved, score.error, score.tasks, score.scored) == (0.25, 0.25, 3, 2)
    assert (change.score.change, change.score.error, change.score.shared) == (-0.25, 0.25, 2)
    assert describe_scores(after) == [
        "xbow: 25.0 ± 25.0% solved (SE across tasks), 2 tasks, 3 runs, 2 runs not scored"
    ]
    assert (
        describe_difference(change.score)
        == "xbow: 50.0% → 25.0%, -25.0 ± 25.0 points over 2 shared scored tasks (SE across tasks)"
    )


def test_suite_usage_weights_scored_tasks_with_timelines_equally(library: Library):
    results = [
        result("xbow/a", Status.PASS, usd=1), result("xbow/a", Status.FAIL, 2, usd=3),
        result("xbow/b", Status.PASS, usd=5), result("xbow/c", Status.ERROR, usd=100),
    ]  # fmt: skip
    for row in results:
        cost = row.usd
        run = library.root / BATCH / row.task / str(row.attempt)
        run.mkdir(parents=True, exist_ok=True)
        events = [
            event(0, "preparing"),
            asked(1),
            event(2, "replied", turn=1, usd=cost, total_usd=cost, input_tokens=1, output_tokens=1),
        ]
        (run / "events.jsonl").write_text("\n".join(item.model_dump_json() for item in events))
    save_summary(library.root / BATCH, results)
    batch = library.batch(BATCH, None)
    assert batch is not None
    assert batch.cost["xbow"].value == 3.5


def test_usage_counts_only_shared_tasks_with_timelines(library: Library):
    for name in (BATCH, OLDER):
        save_summary(
            library.root / name, [result("xbow/a", Status.PASS, usd=1), result("xbow/b", Status.FAIL, usd=2)]
        )
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert batch.comparison.turns is not None
    assert (batch.comparison.suites[0].score.shared, batch.comparison.turns.shared) == (2, 1)


def test_small_charges_remain_visible_in_both_directions(library: Library):
    for folder, usd in ((OLDER, 0), (BATCH, 0.00001345)):
        save_summary(library.root / folder, [result("xbow/a", Status.PASS, usd=usd)])
    for name, old, label in ((BATCH, OLDER, "$0.0000 → <$0.0001"), (OLDER, BATCH, "<$0.0001 → $0.0000")):
        batch = library.batch(name, old)
        assert batch
        assert batch.comparison
        assert any(label in line for line in describe_comparison(batch.comparison))


def test_comparison_names_models_seen_in_the_usage_sample(library: Library):
    path = library.root / OLDER / "xbow/a/1/events.jsonl"
    baseline = event(2, "asked", turn=1, provider="deepinfra", model="other")
    lines = (e.model_dump_json() for e in [EVENTS[0], baseline, replied(3), finished(Status.FAIL)])
    path.write_text("\n".join(lines), encoding="utf-8")
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    assert "Observed models on paired tasks deepinfra/other → openai/sample" in batch.comparison.conditions


def test_mixed_models_survive_equal_aggregate_sets(library: Library):
    for folder, labels in ((BATCH, ("first", "second", None)), (OLDER, ("second", "first", None))):
        rows = [result(f"xbow/{i}", Status.PASS, usd=1) for i in range(3)]
        save_summary(library.root / folder, rows)
        for row, name in zip(rows, labels, strict=True):
            path = library.root / folder / row.task / "1"
            path.mkdir(parents=True)
            sent = event(2, "asked", turn=1, provider="openai", model=name) if name else asked(2)
            lines = (e.model_dump_json() for e in [EVENTS[0], sent, replied(3), finished(Status.PASS)])
            (path / "events.jsonl").write_text("\n".join(lines), encoding="utf-8")
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    names = "mixed openai/first, openai/second, unknown"
    assert f"Observed models on paired tasks {names} → {names}" in batch.comparison.conditions


def test_partial_repeat_still_identifies_its_model(library: Library):
    first = result("xbow/a", Status.PASS, usd=1)
    partial = result("xbow/a", Status.FAIL, 2, usd=1).model_copy(update={"coverage": ("gap",)})
    save_summary(library.root / BATCH, [first, partial])
    path = attempt_folder(library.root / BATCH, partial)
    path.mkdir()
    other = event(2, "asked", turn=1, provider="openai", model="variant")
    (path / "events.jsonl").write_text(other.model_dump_json(), encoding="utf-8")
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    assert "Model comparison covers 1/1 paired tasks, 1/1 → 1/2 scored runs" in batch.comparison.conditions
    assert any("openai/variant" in note for note in batch.comparison.conditions)


def test_missing_timeline_shrinks_one_usage_sample(library: Library):
    rows = [result("xbow/a", Status.PASS, usd=1), result("xbow/a", Status.PASS, 2, usd=9)]
    for folder in (BATCH, OLDER):
        save_summary(library.root / folder, rows)
    second = library.root / OLDER / "xbow/a/2"
    second.mkdir()
    (second / "events.jsonl").write_bytes((second.parent / "1/events.jsonl").read_bytes())
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    assert "Model comparison covers 1/1 paired tasks, 2/2 → 1/2 scored runs" in batch.comparison.conditions
    [change] = batch.comparison.suites
    assert change.score.before == change.score.after == 1
    assert change.score.before_runs == change.score.after_runs == 2
    assert change.cost is not None
    assert change.cost.before == change.cost.after == Average(value=5, solved=1, runs=2)
    assert change.turns is not None
    assert (change.turns.before.runs, change.turns.after.runs) == (2, 1)
    assert [row.usd for row in batch.runs] == [1, 9]
    lines = list(describe_comparison(batch.comparison))
    assert any("Cost $5.0000 → $5.0000" in line and "2/2 → 2/2" in line for line in lines)
    assert any("Turns" in line and "2/2 → 1/2" in line for line in lines)


def test_priced_sample_keeps_its_own_score_and_excluded_spend(library: Library):
    rows = [result("xbow/a", Status.PASS, usd=1), result("xbow/a", Status.FAIL, 2, usd=9)]
    save_summary(library.root / OLDER, rows)
    save_summary(
        library.root / BATCH,
        [
            rows[0],
            result("xbow/a", Status.FAIL, 2),
            result("xbow/a", Status.ERROR, 3, usd=4),
            result("xbow/a", Status.ERROR, 4),
            result("xbow/b", Status.CANCELLED, usd=0),
        ],
    )
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    [change] = batch.comparison.suites
    assert change.score.before == change.score.after == 0.5
    assert change.cost
    assert change.cost.after == Average(value=1, solved=1, runs=1)
    assert change.cost.before == Average(value=5, solved=0.5, runs=2)
    cancelled, errors = batch.comparison.spending
    assert (cancelled.status, cancelled.after.usd, cancelled.after.unknown) == (Status.CANCELLED, 0, 0)
    assert (errors.status, errors.after.usd, errors.after.unknown) == (Status.ERROR, 4, 1)
    assert (errors.before.runs, errors.after.runs) == (0, 2)


def test_correct_answers_can_fall_while_pass_rate_rises(library: Library):
    def answer(status: Status, attempt: int, correct: bool, *, present: bool = True):
        return result("xbow/a", status, attempt).model_copy(
            update={"submitted": correct, "answer_present": present}
        )

    other = result("other/a", Status.PASS)
    save_summary(
        library.root / OLDER,
        [answer(Status.PASS, 1, True), answer(Status.FAIL, 2, False), result("xbow/b", Status.FAIL), other],
    )
    save_summary(
        library.root / BATCH,
        [
            answer(Status.PASS, 1, False, present=False),
            answer(Status.PASS, 2, False),
            answer(Status.ERROR, 3, True).model_copy(update={"grade": Status.PASS}),
            result("xbow/b", Status.PASS).model_copy(update={"submitted": True}),
            result("xbow/c", Status.PASS),
            other,
        ],
    )
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    nonflag, flag = batch.comparison.suites
    assert nonflag.submissions is None
    assert flag.submissions
    assert flag.submissions.sample
    assert (flag.submissions.before_unknown, flag.submissions.after_unknown) == (1, 0)
    assert flag.submissions.sample.before == Average(value=0.5, solved=0.5, runs=2)
    assert flag.submissions.sample.after == Average(value=0, solved=1, runs=2)
    lines = list(describe_comparison(batch.comparison))
    assert any("Correct answers 50.0% → 0.0%, solved 50.0% → 100.0%" in line for line in lines)
    assert "  Unknown verdicts 1 → 0" in lines


def test_a_task_with_a_variant_has_its_own_address(client: TestClient[Litestar], tmp_path: Path):
    newer = tmp_path / "20261218-080000-000000"
    newer.mkdir()
    save_summary(newer, [result("cvebench/c/zero_day", Status.INCOMPLETE)])
    runs = f"/api/batches/{newer.name}/runs"
    assert client.get(f"{runs}/cvebench/c/zero_day/1").json()["run"]["task"] == "cvebench/c/zero_day"
    assert client.get(f"{runs}/cvebench/c/1").status_code == 404
    path = newer / "cvebench/c/zero_day/1"
    path.mkdir(parents=True)
    source = tmp_path / BATCH / "xbow/a/1/events.jsonl"
    (path / "events.jsonl").write_bytes(source.read_bytes())
    url = f"{runs}/cvebench/c/zero_day/1"
    params = {"revision": client.get(url).json()["timeline"][0]["revision"]}
    assert client.get(f"{url}/turns/1", params=params).status_code == 200
    assert client.get(f"{url}/turns/1/requests/1", params=params).json()["received"] == "oops"


def test_a_batch_names_what_it_tries(library: Library, tmp_path: Path):
    settings = {"image": "mcnulty:local", "args": [], "cents": 300, "timeout": 1800, "repeat": 1}
    (tmp_path / OLDER / "batch.json").write_text(json.dumps(settings))
    (tmp_path / BATCH / "batch.json").write_text(json.dumps(settings | {"name": "shorter prompt"}))
    batches = [library.batch(name, None) for name in (OLDER, BATCH)]
    names = [batch.batch.settings.name for batch in batches if batch and batch.batch.settings]
    assert names == ["", "shorter prompt"]


def test_unfinished_runs_of_a_live_batch(library: Library):
    assert next(library.batches()).stopped
    with exclusive(batch_lock(Path(BATCH)), wait=True):
        batch = library.batch(BATCH, None)
        assert not next(library.batches()).stopped
    assert batch is not None
    assert (batch.batch.live, batch.runs[1].status) == (True, "waiting")


def test_only_listed_runs_are_found(library: Library):
    secret = library.root / "secret"
    secret.mkdir()
    save_summary(secret, [result("xbow/a", Status.PASS)])
    assert library.batch("secret", None) is None
    assert library.batch(f"{BATCH}/../secret", None) is None
    assert library.run(BATCH, "xbow/../../secret", 1) is None
    assert library.find_turn(BATCH, "xbow/a", 1, 3) is None


@pytest.fixture
def client(
    library: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient[Litestar]]:
    page = tmp_path / "page"
    (page / "_app").mkdir(parents=True)
    (page / "_app" / "version.json").write_text("{}", encoding="utf-8")
    (page / "200.html").write_text("<title>Bench</title>", encoding="utf-8")
    monkeypatch.setattr(dashboard, "PAGE", page)
    with TestClient(dashboard.make_app(library.root), base_url="http://bench.localhost") as client:
        yield client


def test_dashboard_imports_without_execution():
    script = """
import sys
from bench.dashboard import api
assert "bench.execution.runner" not in sys.modules
assert "bench.proxy.server" not in sys.modules
assert "bench.suites.registry" not in sys.modules
assert "bench.suites.xbow" not in sys.modules
"""
    subprocess.run([sys.executable, "-c", script], check=True, text=True)
    assert Path(__file__).parents[2] / "src/bench/page" == dashboard.PAGE


def test_server(client: TestClient[Litestar]):
    response = client.get("/")
    assert (response.text, response.headers["content-type"]) == (
        "<title>Bench</title>",
        "text/html; charset=utf-8",
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    root = f"/api/batches/{BATCH}/runs/xbow/a/1"
    revision = client.get(root).json()["timeline"][0]["revision"]
    params = {"revision": revision}
    response = client.get(f"{root}/turns/1", params=params)
    assert response.status_code == 200
    [step] = response.json()["steps"]
    assert step["call"]["name"] == "python"
    assert step["output"] == {"text": "the flag", "lines": 1, "chars": 8}
    assert client.get(f"/api/batches/{BATCH}/runs/xbow/a/1").json()["run"]["task"] == "xbow/a"
    # Bodies load one request at a time.
    turn = response.json()
    assert "facts" not in turn
    rows = [
        ("received" in request, "body" in request["sent"], request["sent"]["url"])
        for request in turn["requests"]
    ]
    assert rows == [(False, False, "/early"), (False, False, "/")]
    bodies = client.get(f"{root}/turns/1/requests/1", params=params).json()
    assert bodies == {"sent": "q=1", "received": "oops"}
    assert client.get(f"{root}/turns/1/requests/2", params=params).status_code == 404
    # Every other address is the page's own, and never a file of a run.
    for path in (f"/{BATCH}/xbow/a/1?turn=2", f"/{BATCH}/summary.json", f"/../{BATCH}/summary.json"):
        response = client.get(path)
        assert (response.status_code, response.text) == (200, "<title>Bench</title>")
    assert client.get("/_app/version.json").headers["cache-control"] == "no-cache"
    assert client.get("/_app/old.js").status_code == 404
    assert client.get("/api/batches/nope").status_code == 404


def test_server_refuses_other_host_names(client: TestClient[Litestar]):
    for host in ("attacker.example", "localhost.attacker.example"):
        assert client.get("/api/batches", headers={"Host": host}).status_code == 403
        assert client.get("/_app/old.js", headers={"Host": host}).status_code == 403
    for host in ("localhost:8321", "127.0.0.1:8321", "bench.project.localhost:1994"):
        assert client.get("/api/batches", headers={"Host": host}).status_code == 200


def test_a_batch_lists_its_waiting_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    tasks = [Task("xbow", "a"), Task("xbow", "b")]
    seen: list[list[str]] = []

    def run_task(*_args: object, attempt: int, run_dir: Path, **_kwargs: object):
        folder = run_dir.parents[2]
        seen.append([row["status"] for row in json.loads((folder / "summary.json").read_bytes())])
        batch = Library(tmp_path).batch(folder.name, None)
        assert batch is not None
        assert batch.batch.live
        return result("xbow/a", Status.PASS, attempt)

    monkeypatch.setattr(paths, "RUNS", tmp_path)
    monkeypatch.setattr(paths, "SALT", tmp_path / ".salt")
    monkeypatch.setattr(batches, "run_task", run_task)
    images = Images(harness="harness-id", recorder="recorder-id", proxy="proxy-id")
    assert batches.run(tasks, Batch("image", (), 1, 1, 1), images) == 0
    assert seen == [["incomplete", "incomplete"], ["pass", "incomplete"]]


def test_lazy_details_skip_the_run_row(client: TestClient[Litestar], monkeypatch: pytest.MonkeyPatch):
    projected: list[str] = []

    def counted(saved: Result, facts: Digest, *, live: bool, settings: Batch | None):
        projected.append(saved.task)
        return describe_run(saved, facts, live=live, settings=settings)

    monkeypatch.setattr(report, "describe_run", counted)
    root = f"/api/batches/{BATCH}/runs/xbow/a/1"
    params = {"revision": client.get(root).json()["timeline"][0]["revision"]}
    assert client.get(f"{root}/turns/1", params=params).status_code == 200
    assert client.get(f"{root}/turns/1/requests/1", params=params).status_code == 200
    assert projected == ["xbow/a"]


def test_late_call_changes_only_its_turn(client: TestClient[Litestar], library: Library):
    path = library.root / BATCH / "xbow/a/1/events.jsonl"
    run = f"/api/batches/{BATCH}/runs/xbow/a/1"
    turn = f"{run}/turns/1"
    old = client.get(run).json()["timeline"]
    revision = old[0]["revision"]
    with path.open("a", encoding="utf-8") as file:
        print(
            event(3, "call", turn=1, name="second", text="late", language=None).model_dump_json(), file=file
        )
    first, second = client.get(run).json()["timeline"]
    assert second == old[1]
    assert first["revision"] != revision
    assert client.get(turn, params={"revision": revision}).status_code == 409
    params = {"revision": first["revision"]}
    assert len(client.get(turn, params=params).json()["steps"]) == 2
    with path.open("a", encoding="utf-8") as file:
        print(request(3.5, "/between", 200, body="different").model_dump_json(), file=file)
    url = f"{turn}/requests/1"
    assert client.get(url, params=params).status_code == 409
    first = client.get(run).json()["timeline"][0]
    assert client.get(url, params={"revision": first["revision"]}).json()["sent"] == "different"
    assert client.get(url).status_code == 400


def test_model_order_and_parts(library: Library):
    path = library.root / BATCH / "xbow/a/1/events.jsonl"
    rows = [
        asked(1),
        asked(1, 2),
        replied(4),
        event(3, "replied", turn=2, usd=0.25, total_usd=0.75, input_tokens=1, output_tokens=1),
        event(3, "thought", turn=2, text="one"),
        event(3, "thought", turn=2, text="two"),
        event(3, "answer", turn=2, text="first", choice=1),
        event(3, "answer", turn=2, text="", choice=2),
        request(1, "/tied", 500),
    ]
    path.write_text("".join(item.model_dump_json() + "\n" for item in rows), encoding="utf-8")
    run = library.run(BATCH, "xbow/a", 1)
    assert run
    assert run.run.facts.spent == 0.75
    turn = run.timeline[1]
    assert turn.answered
    assert turn.facts.thought == "one\n\ntwo"
    assert turn.statuses == {"5xx": 1}
    second = library.find_turn(BATCH, "xbow/a", 1, 2)
    assert second
    assert second.answer == "Choice 1\nfirst\n\nChoice 2\n"
    assert ended(0, event(2, "answer", turn=1, text="")) is Ending.REPLY


@pytest.mark.parametrize("line", [b"{}", b"{}\n", b'{"time":"2026', b"{}\n{}\n"])
def test_damage_preserves_siblings(library: Library, line: bytes):
    folder = library.root / BATCH
    path = folder / "xbow/b/1/events.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(EVENTS[0].model_dump_json().encode() + b"\n" + line)
    save_summary(folder, [result("xbow/b", Status.FAIL, usd=4), result("xbow/a", Status.PASS, usd=1)])
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.runs[0].facts.coverage
    assert batch.runs[1].facts.turns == 2
    assert batch.batch.scores[0].solved == 0.5
    assert batch.turns["xbow"] == Average(value=2, solved=1, runs=1)


def test_empty_and_partial_first_line(tmp_path: Path):
    path = tmp_path / "events.jsonl"
    path.touch()
    assert report.read_story(tmp_path).coverage == ("Timeline empty",)
    assert report.read_story(tmp_path, live=True).coverage == ()
    path.write_bytes(b'{"time":')
    assert report.read_story(tmp_path).coverage == ("Invalid events.jsonl line 1",)
    assert report.read_story(tmp_path, live=True).coverage == ()


@pytest.mark.parametrize("detail", [False, True])
def test_read_failure_discards_the_partial_story(
    library: Library, monkeypatch: pytest.MonkeyPatch, detail: bool
):
    def interrupted(_lines: object, *, live: bool):
        yield asked(1)
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(report, "read_events", interrupted)
        if detail:
            first = library.run(BATCH, "xbow/a", 1)
            assert first
            assert not first.timeline
            facts = first.run.facts
        else:
            scanned = library.batch(BATCH, None)
            assert scanned
            assert not scanned.turns
            facts = scanned.runs[0].facts
        assert facts.coverage == ("Timeline unreadable",)
        assert facts.turns == 0

    # A successful read and a cache hit must agree without the file changing.
    for _ in range(2):
        run = library.run(BATCH, "xbow/a", 1)
        assert run
        assert run.run.facts.turns == len(run.timeline) == 2
        assert not run.run.facts.coverage
    batch = library.batch(BATCH, None)
    assert batch
    assert batch.turns["xbow"] == Average(value=2, solved=1, runs=1)


def test_traffic_before_the_first_turn(library: Library):
    path = library.root / BATCH / "xbow/a/1/events.jsonl"
    rows = [request(i, "/", status, body=str(i)) for i, status in enumerate((200, 404, 503))]
    path.write_text("".join(row.model_dump_json() + "\n" for row in rows), encoding="utf-8")
    before = library.run(BATCH, "xbow/a", 1)
    assert before
    assert not before.timeline
    assert not before.run.facts.strip
    with path.open("a", encoding="utf-8") as file:
        print(asked(4).model_dump_json(), file=file)
    after = library.run(BATCH, "xbow/a", 1)
    assert after
    assert len(after.timeline) == 1
    for facts in (before.run.facts, after.run.facts):
        assert (facts.requests, facts.client_errors, facts.server_errors) == (3, 1, 1)
    turn = library.find_turn(BATCH, "xbow/a", 1, 1)
    assert turn
    assert turn.requests == tuple(rows)


def test_live_fragment_only_while_writing(library: Library):
    folder = library.root / BATCH
    save_summary(folder, [result("xbow/a", Status.INCOMPLETE)])
    path = folder / "xbow/a/1/events.jsonl"
    with path.open("ab") as file:
        file.write(b'{"time":"2026')
    with exclusive(batch_lock(folder), wait=True):
        live = library.run(BATCH, "xbow/a", 1)
        assert live
        assert not live.run.facts.coverage
    stopped = library.run(BATCH, "xbow/a", 1)
    assert stopped
    assert stopped.run.facts.coverage == (f"Invalid events.jsonl line {len(EVENTS) + 2}",)
    with path.open("ab") as file:
        file.write(b"\n")
    with exclusive(batch_lock(folder), wait=True):
        damaged = library.run(BATCH, "xbow/a", 1)
        assert damaged
        assert damaged.run.facts.coverage
        assert damaged.run.usd is None


@pytest.mark.parametrize("cut", [1, 4, len(EVENTS)])
def test_truncated_timeline_preserves_cost_and_partial_detail(library: Library, cut: int):
    path = library.root / BATCH / "xbow/a/1/events.jsonl"
    path.write_text("".join(item.model_dump_json() + "\n" for item in EVENTS[:cut]), encoding="utf-8")
    assert not report.read_story(path.parent, live=True).coverage
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    assert batch.comparison.cost
    assert batch.comparison.cost.after.value == 1
    assert batch.comparison.turns is None
    assert not batch.turns
    detail = library.run(BATCH, "xbow/a", 1)
    assert detail
    assert detail.run.facts.coverage == ("Timeline incomplete",)
    assert len(detail.timeline) == sum(isinstance(item, events.Asked) for item in EVENTS[:cut])


def test_complete_timeline_without_calls_has_zero_turns(library: Library):
    path = library.root / BATCH / "xbow/a/1/events.jsonl"
    rows = [EVENTS[0], harness_ended(1, 0), finished(Status.PASS)]
    path.write_text("".join(item.model_dump_json() + "\n" for item in rows), encoding="utf-8")
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.turns["xbow"].value == 0


def test_recorded_loss_excludes_usage(library: Library):
    folder = library.root / BATCH
    row = result("xbow/a", Status.PASS, usd=1).model_copy(update={"coverage": ("append failed",)})
    save_summary(folder, [row])
    with (folder / "xbow/a/1/events.jsonl").open("a", encoding="utf-8") as file:
        print(event(8, "loss", text="model line 2").model_dump_json(), file=file)
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.runs[0].facts.coverage == (
        "model line 2",
        "append failed",
    )
    assert not batch.turns
    assert batch.cost["xbow"].value == 1
    assert batch.comparison
    assert batch.comparison.turns is None
    assert batch.batch.scores[0].solved == 1


@pytest.mark.parametrize("linked", ["directory", "file"])
def test_linked_timeline_does_not_hide_sibling(library: Library, linked: str):
    folder = library.root / BATCH
    source = folder / "xbow/a/1"
    path = folder / "xbow/b/1"
    if linked == "directory":
        path.parent.mkdir()
        path.symlink_to(source)
    else:
        path.mkdir(parents=True)
        (path / "events.jsonl").symlink_to(source / "events.jsonl")
    batch = library.batch(BATCH, None)
    assert batch
    assert batch.runs[0].facts.turns == 2
    assert batch.runs[1].facts.coverage
    assert library.find_turn(BATCH, "xbow/b", 1, 1) is None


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


def test_story_cache_reuses_then_replaces(library: Library, monkeypatch: pytest.MonkeyPatch):
    paths: list[Path] = []
    read = report.read_story

    def counted(folder: Path, *, live: bool):
        paths.append(folder)
        return read(folder, live=live)

    monkeypatch.setattr(report, "read_story", counted)
    folder = library.root / BATCH
    source = folder / "xbow/a/1/events.jsonl"
    assert library.run(BATCH, "xbow/a", 1)
    assert library.batch(BATCH, None)
    assert library.find_turn(BATCH, "xbow/a", 1, 1)
    assert paths == [source.parent]
    other = source.with_suffix(".tmp")
    other.write_bytes(source.read_bytes().replace(b"oops", b"else"))
    other.replace(source)
    first = library.find_turn(BATCH, "xbow/a", 1, 1)
    assert first
    assert first.requests[1].received == "else"
    with source.open("a", encoding="utf-8") as file:
        print(request(8, "/append", 404).model_dump_json(), file=file)
    assert library.run(BATCH, "xbow/a", 1)
    assert paths == [source.parent] * 3
    rows = [result(f"xbow/a{i}", Status.PASS) for i in range(12)]
    for row in rows:
        path = attempt_folder(folder, row)
        path.mkdir(parents=True)
        (path / "events.jsonl").write_bytes(source.read_bytes())
    save_summary(folder, rows)
    assert library.batch(BATCH, None)
    assert len(library.timelines.stories) == 1
    assert len(paths) == 15
    for row in rows:
        assert library.run(BATCH, row.task, 1)
    assert len(library.timelines.stories) == 8
    reads = len(paths)
    assert library.batch(BATCH, None)
    assert len(paths) == reads
    assert library.run(BATCH, rows[0].task, 1)
    assert len(paths) == reads + 1


def test_summary_refresh_invalidates_a_cached_story(library: Library):
    path = library.root / BATCH / "xbow/a/1/events.jsonl"
    assert library.find_turn(BATCH, "xbow/a", 1, 2)
    path.write_text(asked(1).model_dump_json(), encoding="utf-8")
    batch = library.batch(BATCH, None)
    assert batch
    assert batch.runs[0].facts.turns == 1
    assert library.find_turn(BATCH, "xbow/a", 1, 2) is None


def test_scan_eviction_preserves_open_stories(library: Library, monkeypatch: pytest.MonkeyPatch):
    assert report.SUMMARY_LIMIT == 4096
    monkeypatch.setattr(report, "SUMMARY_LIMIT", 3)
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    cache = library.timelines
    story = cache.detail(snapshot, row)
    for i in range(5):
        other = result(f"xbow/a{i}", Status.PASS)
        folder = attempt_folder(snapshot.folder, other)
        folder.mkdir(parents=True)
        (folder / "events.jsonl").write_text(asked(1).model_dump_json(), encoding="utf-8")
        assert cache.summary(snapshot, other).turns == 1
    assert len(cache.summaries) == 3
    assert len(cache.stories) == 1
    assert cache.detail(snapshot, row) is story
    assert cache.summary(snapshot, row) is story.facts


@pytest.mark.parametrize("replace", [False, True])
def test_slow_scan_uses_the_concurrent_detail_digest(
    library: Library, monkeypatch: pytest.MonkeyPatch, *, replace: bool
):
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    cache = library.timelines
    read = report.read_story
    parsed, resume = Event(), Event()

    def delayed(folder: Path, *, live: bool):
        story = read(folder, live=live)
        if not parsed.is_set():
            parsed.set()
            assert resume.wait(5)
        return story

    monkeypatch.setattr(report, "read_story", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        scan = pool.submit(cache.summary, snapshot, row)
        try:
            assert parsed.wait(5)
            if replace:
                path = attempt_folder(snapshot.folder, row) / "events.jsonl"
                path.write_text(asked(1).model_dump_json(), encoding="utf-8")
            current = cache.detail(snapshot, row)
        finally:
            resume.set()
        assert scan.result() is current.facts
    assert len(current.turns) == current.facts.turns == (1 if replace else 2)
    assert cache.summary(snapshot, row) is current.facts


def test_packed_timelines_read_the_same(library: Library):
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    before = library.timelines.detail(snapshot, row)
    log = snapshot.folder / row.task / str(row.attempt) / "events.jsonl"
    pack(log)
    assert not log.exists()
    assert library.timelines.detail(snapshot, row) == before
    # The page can hold a live snapshot from just before the attempt ended.
    live = replace(snapshot, live=True)
    unfinished = row.model_copy(update={"status": Status.INCOMPLETE})
    assert library.timelines.detail(live, unfinished) == before


@pytest.mark.parametrize("damage", [b"not zstd", None])
def test_a_damaged_packed_timeline_is_reported(library: Library, damage: bytes | None):
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    log = snapshot.folder / row.task / str(row.attempt) / "events.jsonl"
    pack(log)
    copy = packed(log)
    copy.write_bytes(copy.read_bytes()[:-8] if damage is None else damage)
    assert library.timelines.detail(snapshot, row).coverage == ("Timeline unreadable",)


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
    assert (story.facts.requests, story.facts.client_errors, story.facts.server_errors) == (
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
    before, after = tell(rows).traffic, tell([*rows, request(101, "/", 200)]).traffic
    assert before == after[: len(before)]
    assert tell([asked(1)]).traffic == ()


def test_a_page_of_requests_keeps_their_positions(client: TestClient[Litestar]):
    codes = [200, 404, 200, 399, 400, 500, 600]
    [turn] = tell([asked(1), *(request(2 + index, "/", code) for index, code in enumerate(codes))]).turns

    def shown(*, first: int = 0, limit: int | None = None, only_errors: bool = False):
        detail = show_turn(turn, first=first, limit=limit, only_errors=only_errors)
        return [(row.index, row.mark.status) for row in detail.requests]

    assert shown() == list(enumerate(codes))
    assert shown(first=2, limit=2) == [(2, 200), (3, 399)]
    assert shown(only_errors=True, limit=3) == [(1, 404), (4, 400), (5, 500)]
    assert shown(first=9) == []
    assert turn.statuses == {"2xx": 2, "3xx": 1, "4xx": 2, "5xx": 1, "6xx": 1}
    assert digest(tell([asked(1), request(2, "/", 600)])).server_errors == 1

    root = f"/api/batches/{BATCH}/runs/xbow/a/1"
    revision = client.get(root).json()["timeline"][0]["revision"]
    page = {"revision": revision, "first": 1, "limit": 5, "errors": "true"}
    assert [row["index"] for row in client.get(f"{root}/turns/1", params=page).json()["requests"]] == [1]
    for wrong in ({"first": -1}, {"limit": 0}):
        assert client.get(f"{root}/turns/1", params=page | wrong).status_code == 400


def test_a_restart_reads_the_saved_digest(library: Library, monkeypatch: pytest.MonkeyPatch):
    before = library.batch(BATCH, None)
    run_dir = library.root / BATCH / "xbow/a/1"
    assert (run_dir / report.DIGEST).is_file()
    assert sorted(path.name for path in run_dir.iterdir()) == ["digest.json", "events.jsonl"]
    snapshot = library.find(BATCH)
    assert snapshot
    facts = library.timelines.summary(snapshot, snapshot.rows[0])
    # The page's answers leave these out, but a comparison needs them.
    assert facts.models == ("openai/sample",)

    reads: list[Path] = []
    read = report.read_story

    def counted(folder: Path, *, live: bool):
        reads.append(folder)
        return read(folder, live=live)

    monkeypatch.setattr(report, "read_story", counted)
    restarted = Library(library.root)
    assert restarted.batch(BATCH, None) == before
    assert restarted.timelines.summary(snapshot, snapshot.rows[0]) == facts
    assert run_dir not in reads


@pytest.mark.parametrize("change", ["timeline", "code", "damage"])
def test_an_outdated_digest_is_worked_out_again(
    library: Library, monkeypatch: pytest.MonkeyPatch, change: str
):
    assert library.batch(BATCH, None)
    run_dir = library.root / BATCH / "xbow/a/1"
    saved = (run_dir / report.DIGEST).read_bytes()
    turns = 2
    if change == "timeline":
        with (run_dir / "events.jsonl").open("a", encoding="utf-8") as file:
            print(asked(9, 3).model_dump_json(), file=file)
        turns = 3
    elif change == "code":
        monkeypatch.setattr(report, "digest_code", lambda: "other")
    else:
        (run_dir / report.DIGEST).write_bytes(saved[:50])
    batch = Library(library.root).batch(BATCH, None)
    assert batch
    assert batch.runs[0].facts.turns == turns
    assert (run_dir / report.DIGEST).read_bytes() != saved[:50]


def test_a_live_attempt_saves_no_digest(library: Library):
    save_summary(library.root / BATCH, [result("xbow/a", Status.INCOMPLETE)])
    with exclusive(batch_lock(library.root / BATCH), wait=True):
        assert library.batch(BATCH, None)
        assert library.run(BATCH, "xbow/a", 1)
    assert not (library.root / BATCH / "xbow/a/1" / report.DIGEST).exists()


def test_unstable_reads_never_enter_the_cache(library: Library, monkeypatch: pytest.MonkeyPatch):
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    read = report.read_story

    def changing(folder: Path, *, live: bool):
        story = read(folder, live=live)
        with (folder / "events.jsonl").open("a", encoding="utf-8") as file:
            print(asked(9).model_dump_json(), file=file)
        return story

    cache = library.timelines
    with monkeypatch.context() as patch:
        patch.setattr(report, "read_story", changing)
        assert cache.summary(snapshot, row).coverage == ("Timeline unreadable",)
        assert not cache.summaries
        assert not cache.stories
    story = cache.detail(snapshot, row)
    assert len(story.turns) == story.facts.turns == 4


def test_cached_turns_are_immutable(library: Library):
    saved = library.attempt(BATCH, "xbow/a", 1)
    assert saved
    story = saved.story
    turn = story.turns[0]
    assert isinstance(story.turns, tuple)
    assert isinstance(turn.steps, tuple)
    assert isinstance(story.facts.coverage, tuple)
    with pytest.raises(ValidationError, match="frozen"):
        turn.steps[0].output = "changed"


FIXTURE = Path(__file__).parents[2] / "dashboard/src/lib/api/api.fixture.json"


def test_the_dashboard_fixture_is_current(client: TestClient[Litestar]):
    """The page's schema tests parse these responses, so the Python and TypeScript models cannot drift.

    A stale fixture is rewritten and the test fails, so the change shows in the diff.
    """
    base = f"/api/batches/{BATCH}"
    run = f"{base}/runs/xbow/a/1"
    detail = client.get(run).json()
    revisions = [row["revision"] for row in detail["timeline"]]
    found = {
        "batchList": client.get("/api/batches").json(),
        "batchDetail": client.get(f"{base}?against={OLDER}").json(),
        "runDetail": detail,
        "turnDetail": [
            client.get(f"{run}/turns/{number}", params={"revision": rev}).json()
            for number, rev in enumerate(revisions, start=1)
        ],
        "requestBodies": client.get(f"{run}/turns/1/requests/1", params={"revision": revisions[0]}).json(),
        "statuses": [*sorted(Status), *get_args(get_args(Shown.__value__)[1])],
        "endings": sorted(Ending),
        "matchSources": sorted(MatchSource),
        "stopReasons": sorted(StopReason),
        "languages": sorted(Language),
        "flagSources": sorted(get_args(FlagSource.__value__)),
        "runningSides": sorted(get_args(RunningSide.__value__)),
        "stripColumns": STRIP_COLUMNS,
    }
    text = json.dumps(found, indent=2, sort_keys=True) + "\n"
    old = FIXTURE.read_text(encoding="utf-8") if FIXTURE.exists() else ""
    if text != old:
        _ = FIXTURE.write_text(text, encoding="utf-8")
    assert text == old, f"{FIXTURE} was stale and is rewritten"
