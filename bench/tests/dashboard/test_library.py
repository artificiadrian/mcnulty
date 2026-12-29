import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from saved import changed
from tasks import CODE, SETUP, task
from timelines import (
    BATCH,
    EVENTS,
    OLDER,
    VARIED,
    Recording,
    asked,
    ended,
    event,
    finished,
    found,
    harness_ended,
    lost,
    record,
    replied,
    request,
    requests,
    rerecord,
    result,
    show,
    tell,
)

from bench import batch as batches
from bench.analysis.comparison import Average
from bench.analysis.database import Database
from bench.analysis.digest import StopCause, digest, run_facts
from bench.analysis.story import Telling
from bench.capture import events
from bench.capture.layout import FINISHED, LIVE, create
from bench.contract import StopReason
from bench.dashboard.library import AbsentError, BatchState, Library
from bench.dashboard.runs import describe_run
from bench.locks import batch_lock, exclusive
from bench.saved.attempts import Planned
from bench.saved.batches import Batch, save_summary
from bench.suites.suite import Task
from bench.terminal.progress import unseen
from bench.verdicts import MatchSource, Status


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
    settings: dict[str, object] = {"image": "test", "args": [], "cents": 1, "timeout": 1, "repeat": 1}
    for folder in (BATCH, OLDER):
        data = settings | bad if folder == OLDER else settings
        _ = (library.root / folder / "batch.json").write_text(json.dumps(data), encoding="utf-8")
    new, old = library.batches()
    assert new.batch.settings
    assert old.batch.settings is None
    assert new.batch.scores[0].solved == 1
    assert old.batch.scores[0].solved == 0


def test_an_unreadable_summary_is_logged_once(library: Library, caplog: pytest.LogCaptureFixture):
    _ = (library.root / OLDER / "summary.json").write_text("[{}]", encoding="utf-8")
    for _ in range(3):
        [batch] = library.batches()
        assert batch.batch.name == BATCH
    assert caplog.messages == [
        f"1 batch is missing from the page, because Bench cannot read the summary.json of {OLDER}"
    ]


def test_an_unreadable_timeline_is_logged_once_with_its_folder(
    library: Library, caplog: pytest.LogCaptureFixture
):
    run = library.root / BATCH / "xbow/a/1"
    run.mkdir(parents=True, exist_ok=True)
    save_summary(library.root / BATCH, [result("xbow/a", Status.PASS)])
    _ = (run / "timeline.db").write_bytes(b"damaged" * 100)
    for _ in range(3):
        assert found(library.run(BATCH, "xbow/a", 1)).run.facts is not None
    assert caplog.messages == [f"Cannot read the timeline in {run}: file is not a database"]


def test_file_only_grade_and_submission_survive_a_harness_error():
    saved = result("xbow/a", Status.ERROR, grade=Status.PASS, submitted=False)
    row = describe_run(saved, run_facts(tell([])), live=False)
    assert (row.grade, row.status, row.submission) == ("pass", "error", "incorrect")
    assert found(row.facts).observation is None


def test_a_live_run_shows_the_highest_price_of_its_lost_replies():
    lost = event(2, "failed", turn=1, status=502, text="lost", usd=0.03)
    start = [event(0, "preparing"), asked(1), lost]
    running = result("xbow/a", Status.INCOMPLETE)
    row = describe_run(running, run_facts(tell(start)), live=True)
    assert (row.usd, row.lost_usd) == (0.03, 0.03)
    # The proxy's total already holds the lost reply.
    again = event(4, "replied", turn=2, usd=0.01, total_usd=0.04, input_tokens=1, output_tokens=1)
    row = describe_run(running, run_facts(tell([*start, asked(3, 2), again])), live=True)
    assert (row.usd, row.lost_usd) == (0.04, 0.03)


def test_free_unknown_and_pending_are_distinct_after_another_reply():
    running = result("xbow/a", Status.INCOMPLETE)
    start = [event(0, "preparing"), asked(1), event(2, "failed", turn=1, status=400, text="", usd=0)]
    assert describe_run(running, run_facts(tell(start)), live=True).usd == 0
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
    assert digest(story).model_errors == 2
    free, unknown, pending, _ = story.turns
    assert free.facts.usd == 0
    assert unknown.facts.usd is None
    assert unknown.facts.failure
    assert pending.facts.usd is None
    assert not pending.facts.failure
    row = describe_run(running, run_facts(story), live=True)
    assert row.usd is None
    assert found(row.facts).spent == 0.5


def test_reported_stop_is_separate_from_observed_timeout_and_grade(library: Library):
    saved = result(
        "xbow/b", Status.PASS, exit_code=None, timed_out=True, submitted=False,
        match_source=MatchSource.ANSWER, stop_reason=StopReason.COMPLETED,
    )  # fmt: skip
    save_summary(library.root / BATCH, [saved])
    detail = found(library.run(BATCH, saved.planned.task, 1))
    assert detail.run.timed_out
    assert detail.exit == "timeout"
    assert detail.run.stop_reason == StopReason.COMPLETED
    assert detail.match_source == MatchSource.ANSWER
    assert detail.run.status == Status.PASS
    assert detail.run.submission == "incorrect"


def test_a_run_without_a_result_shows_the_timeout_its_timeline_saw(library: Library):
    unfinished = result("xbow/a", Status.INCOMPLETE)
    folder = library.root / BATCH / unfinished.planned.id
    _ = rerecord(folder, [event(0, "preparing"), asked(1), harness_ended(9, None, timed_out=True)])
    save_summary(library.root / BATCH, [unfinished])
    detail = found(library.run(BATCH, "xbow/a", 1))
    assert detail.exit == "timeout"
    assert detail.run.timed_out


def test_unknown_final_cost_is_distinct_from_zero_and_live_spending():
    facts = run_facts(tell(EVENTS))
    failed = result("xbow/a", Status.ERROR)
    assert describe_run(failed, facts, live=False).usd is None
    assert describe_run(failed, run_facts(tell([])), live=False).usd is None
    zero = changed(failed, usd=0.0)
    assert describe_run(zero, facts, live=False).usd == 0
    running = result("xbow/a", Status.INCOMPLETE)
    assert describe_run(running, facts, live=True).usd == facts.digest.spent


def test_a_batch_names_what_it_tries(library: Library, tmp_path: Path):
    settings: dict[str, object] = {
        "image": "mcnulty:local",
        "args": [],
        "cents": 300,
        "timeout": 1800,
        "repeat": 1,
    }
    _ = (tmp_path / OLDER / "batch.json").write_text(json.dumps(settings))
    _ = (tmp_path / BATCH / "batch.json").write_text(json.dumps(settings | {"name": "shorter prompt"}))
    batches = [library.batch(name, None) for name in (OLDER, BATCH)]
    names = [batch.batch.settings.name for batch in batches if batch and batch.batch.settings]
    assert names == ["", "shorter prompt"]


def test_unfinished_runs_of_a_live_batch(library: Library):
    with exclusive(batch_lock(Path(BATCH)), wait=True):
        batch = found(library.batch(BATCH, None))
        assert next(library.batches()).batch == batch.batch
    assert (batch.batch.state, batch.runs[1].status) == (BatchState.RUNNING, "waiting")


@pytest.mark.parametrize("last", [Status.INCOMPLETE, Status.CANCELLED, Status.FAIL])
def test_the_list_and_the_batch_agree_on_its_state(library: Library, last: Status):
    save_summary(library.root / BATCH, [result("xbow/a", Status.PASS), result("xbow/b", last)])
    batch = found(library.batch(BATCH, None))
    assert batch.batch.state is (BatchState.COMPLETED if last is Status.FAIL else BatchState.STOPPED)
    assert next(library.batches()).batch == batch.batch


def revision_of(library: Library, number: int = 1):
    return found(library.run(BATCH, "xbow/a", 1)).timeline[number - 1].revision


def test_only_listed_runs_are_found(library: Library):
    secret = library.root / "secret"
    secret.mkdir()
    save_summary(secret, [result("xbow/a", Status.PASS)])
    assert library.batch("secret", None) is None
    assert library.batch(f"{BATCH}/../secret", None) is None
    assert library.run(BATCH, "xbow/../../secret", 1) is None
    with pytest.raises(AbsentError), library.open_turn(BATCH, "xbow/a", 1, 3, revision_of(library)):
        pass


@pytest.mark.usefixtures("no_docker")
def test_a_batch_lists_its_waiting_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    tasks = [task("xbow", "a"), task("xbow", "b")]
    seen: list[list[str]] = []

    def run_task(chosen: Task, planned: Planned, *_args: object, run_dir: Path, **_kwargs: object):
        folder = run_dir.parents[2]
        seen.append([row["status"] for row in json.loads((folder / "summary.json").read_bytes())])
        batch = found(Library(tmp_path).batch(folder.name, None))
        assert batch.batch.state is BatchState.RUNNING
        return result(chosen.id, Status.PASS, planned.attempt)

    monkeypatch.setattr(batches, "run_task", run_task)
    assert batches.run(tasks, Batch("image", (), 1, 1, 1), SETUP.models, tmp_path, CODE, unseen) == 0
    assert seen == [["incomplete", "incomplete"], ["pass", "incomplete"]]


def test_model_order_and_parts(library: Library):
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
    _ = rerecord(library.root / BATCH / "xbow/a/1", rows)
    run = found(library.run(BATCH, "xbow/a", 1))
    assert found(run.run.facts).spent == 0.75
    turn = run.timeline[1]
    assert turn.answered
    assert turn.facts.thought == "one\n\ntwo"
    assert turn.statuses == {"5xx": 1}
    assert show(rows, 2).answer == "Choice 1\nfirst\n\nChoice 2\n"
    assert ended(0, event(2, "answer", turn=1, text="")) is StopCause.REPLY


def damage(path: Path, how: str):
    """Leave a finished timeline that cannot be read."""
    if how == "other file":
        _ = path.write_bytes(b"no database, and longer than a header " * 9)
    elif how == "cut":
        _ = path.write_bytes(path.read_bytes()[: 5 * 4096])
    else:
        with closing(sqlite3.connect(path, autocommit=True)) as connection:
            _ = connection.execute(
                "PRAGMA user_version = 99" if how == "newer" else "PRAGMA application_id = 7"
            )


@pytest.mark.parametrize("how", ["other file", "cut", "newer", "foreign"])
def test_damage_preserves_siblings(library: Library, caplog: pytest.LogCaptureFixture, how: str):
    folder = library.root / BATCH
    damage(record(folder / "xbow/b/1", VARIED), how)
    save_summary(folder, [result("xbow/b", Status.FAIL, usd=4), result("xbow/a", Status.PASS, usd=1)])
    batch = found(library.batch(BATCH, OLDER))
    assert found(batch.runs[0].facts).problem == "unreadable"
    assert found(batch.runs[1].facts).turns == 2
    assert batch.batch.scores[0].solved == 0.5
    assert batch.turns["xbow"] == Average(value=2, solved=1, runs=1)
    assert found(library.run(BATCH, "xbow/b", 1)).timeline == ()
    if how == "newer":
        assert "has layout 99, and this Bench reads layout 1" in caplog.text


def test_a_timeline_without_rows_is_empty(library: Library):
    folder = library.root / BATCH
    save_summary(folder, [result("xbow/b", Status.INCOMPLETE)])
    path = folder / "xbow/b/1"
    path.mkdir(parents=True)
    # Bench was killed right after it had made the file.
    (path / LIVE).touch()
    assert found(found(library.run(BATCH, "xbow/b", 1)).run.facts).problem == "missing"
    (path / LIVE).unlink()
    create(path / LIVE).close()
    assert found(found(library.run(BATCH, "xbow/b", 1)).run.facts).problem == "empty"
    with exclusive(batch_lock(folder), wait=True):
        assert found(found(library.run(BATCH, "xbow/b", 1)).run.facts).problem is None


@pytest.mark.parametrize("detail", [False, True])
def test_read_failure_discards_the_partial_story(
    library: Library, monkeypatch: pytest.MonkeyPatch, detail: bool
):
    advance = Telling.advance

    def interrupted(telling: Telling, database: Database):
        advance(telling, database)
        raise sqlite3.DatabaseError

    with monkeypatch.context() as patch:
        patch.setattr(Telling, "advance", interrupted)
        if detail:
            first = found(library.run(BATCH, "xbow/a", 1))
            assert not first.timeline
            facts = found(first.run.facts)
        else:
            scanned = found(library.batch(BATCH, None))
            assert not scanned.turns
            facts = found(scanned.runs[0].facts)
        assert facts.problem == "unreadable"
        assert facts.turns == 0

    # A successful read and a cache hit must agree without the file changing.
    for _ in range(2):
        run = found(library.run(BATCH, "xbow/a", 1))
        assert found(run.run.facts).turns == len(run.timeline) == 2
        assert found(run.run.facts).complete
    batch = found(library.batch(BATCH, None))
    assert batch.turns["xbow"] == Average(value=2, solved=1, runs=1)


def test_traffic_before_the_first_turn(library: Library):
    path = library.root / BATCH / "xbow/a/1"
    rows = [request(i, "/", status, body=str(i)) for i, status in enumerate((200, 404, 503))]
    _ = rerecord(path, rows)
    before = found(library.run(BATCH, "xbow/a", 1))
    assert not before.timeline
    assert not found(before.run.facts).strip
    _ = rerecord(path, [*rows, asked(4)])
    after = found(library.run(BATCH, "xbow/a", 1))
    assert len(after.timeline) == 1
    for facts in (found(before.run.facts), found(after.run.facts)):
        assert (facts.requests, facts.client_errors, facts.server_errors) == (3, 1, 1)
    assert [row.sent.text for row in requests(path)[0] if row.sent] == ["0", "1", "2"]


def test_a_killed_run_is_incomplete_but_shows_what_was_written(library: Library):
    folder = library.root / BATCH
    save_summary(folder, [result("xbow/a", Status.INCOMPLETE)])
    path = folder / "xbow/a/1"
    (path / FINISHED).unlink()
    recording = Recording(path)
    _ = recording.put(*EVENTS)
    with exclusive(batch_lock(folder), wait=True):
        live = found(library.run(BATCH, "xbow/a", 1))
        assert found(live.run.facts).complete
    stopped = found(library.run(BATCH, "xbow/a", 1))
    facts = found(stopped.run.facts)
    assert (facts.problem, facts.gaps, facts.complete) == ("incomplete", 0, False)
    assert [turn.facts for turn in stopped.timeline] == [turn.facts for turn in live.timeline]
    # A page that has opened a turn goes on with it.
    assert [turn.revision for turn in stopped.timeline] == [turn.revision for turn in live.timeline]


@pytest.mark.parametrize("cut", [1, 4, len(EVENTS)])
def test_truncated_timeline_preserves_cost_and_partial_detail(library: Library, cut: int):
    _ = rerecord(library.root / BATCH / "xbow/a/1", EVENTS[:cut])
    batch = found(library.batch(BATCH, OLDER))
    comparison = found(batch.comparison)
    assert comparison.cost
    assert comparison.cost.after.value == 1
    assert comparison.turns is None
    assert not batch.turns
    detail = found(library.run(BATCH, "xbow/a", 1))
    assert found(detail.run.facts).problem == "incomplete"
    assert len(detail.timeline) == sum(isinstance(item, events.Asked) for item in EVENTS[:cut])


def test_complete_timeline_without_calls_has_zero_turns(library: Library):
    _ = rerecord(library.root / BATCH / "xbow/a/1", [EVENTS[0], harness_ended(1, 0), finished(Status.PASS)])
    batch = found(library.batch(BATCH, OLDER))
    assert batch.turns["xbow"].value == 0


def test_recorded_loss_excludes_usage(library: Library):
    folder = library.root / BATCH
    row = result("xbow/a", Status.PASS, usd=1)
    save_summary(folder, [row])
    _ = rerecord(folder / "xbow/a/1", [*EVENTS, finished(Status.PASS), lost(8, "model line 2")])
    batch = found(library.batch(BATCH, OLDER))
    facts = found(batch.runs[0].facts)
    assert (facts.gaps, facts.complete) == (1, False)
    assert not batch.turns
    assert batch.cost["xbow"].value == 1
    comparison = found(batch.comparison)
    assert comparison.turns is None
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
        (path / FINISHED).symlink_to(source / FINISHED)
    batch = found(library.batch(BATCH, None))
    assert found(batch.runs[0].facts).turns == 2
    assert not found(batch.runs[1].facts).complete
    with pytest.raises(AbsentError), library.open_turn(BATCH, "xbow/b", 1, 1, revision_of(library)):
        pass


def test_attempts_of_a_live_batch_run_or_wait(library: Library):
    folder = library.root / BATCH
    save_summary(folder, [result("xbow/a", Status.INCOMPLETE, attempt) for attempt in (1, 2)])
    with exclusive(batch_lock(folder), wait=True):
        for attempt in (1, 2):
            run = found(library.run(BATCH, "xbow/a", attempt))
            assert [other.status for other in run.attempts] == ["running", "waiting"]
    assert {other.status for other in found(library.run(BATCH, "xbow/a", 1)).attempts} == {"incomplete"}
