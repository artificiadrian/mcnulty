import json
import random
import sqlite3
from pathlib import Path

import pytest
from old_timelines import old_lines, to_old, write_old
from tasks import console
from timelines import (
    BATCH,
    EVENTS,
    VARIED,
    Item,
    asked,
    callback,
    coverage,
    event,
    finished,
    harness_ended,
    replied,
    request,
    rows,
    table,
)

from bench.analysis.database import open_timeline
from bench.analysis.exchanges import list_requests
from bench.analysis.groups import RequestGroup, group_turn
from bench.analysis.opened import open_turn, read_compaction
from bench.analysis.timelines import DIGEST, read_story
from bench.capture.layout import FINISHED
from bench.conversion import convert as conversion
from bench.conversion.convert import BACKUP, Outcome, convert, convert_run
from bench.locks import batch_lock, exclusive
from bench.saved.archive import pack
from bench.verdicts import Status

WHOLE: list[Item] = [*EVENTS, finished(Status.PASS)]


@pytest.fixture
def run_dir(tmp_path: Path):
    return tmp_path / BATCH / "xbow/a/1"


def names(folder: Path):
    return sorted(path.name for path in folder.rglob("*") if path.is_file())


def write_lines(run_dir: Path, *lines: str | bytes):
    run_dir.mkdir(parents=True)
    data = b"\n".join(line if isinstance(line, bytes) else line.encode() for line in lines)
    _ = (run_dir / "events.jsonl").write_bytes(data + b"\n")


def line(item: Item, **changes: object):
    return json.dumps(json.loads(to_old(item).model_dump_json()) | changes)


def turn_of(run_dir: Path, number: int = 1):
    """What a converted turn holds, by the functions that the page uses."""
    story = read_story(run_dir)
    with open_timeline(run_dir) as database:
        turn = open_turn(database, number, story.turns[number - 1].revision)
        assert turn
        return list_requests(database, turn), group_turn(database, turn), read_compaction(database, turn)


@pytest.mark.parametrize("packed", [False, True])
def test_a_run_is_replaced_and_its_earlier_file_kept(tmp_path: Path, run_dir: Path, packed: bool):
    log = write_old(run_dir, WHOLE)
    if packed:
        pack(log)
    [original] = run_dir.iterdir()
    before = original.read_bytes()
    report = convert_run(run_dir, tmp_path / "backup/1")
    assert (report.outcome, report.gaps, report.before) == (Outcome.CONVERTED, 0, len(before))
    assert names(run_dir) == [DIGEST, FINISHED]
    assert (tmp_path / "backup/1" / original.name).read_bytes() == before
    assert names(tmp_path / "backup") == [original.name]
    story = read_story(run_dir)
    assert (len(story.turns), story.problem, coverage(story)) == (2, None, ())


@pytest.mark.parametrize("seed", range(20))
def test_varied_runs_tell_the_same(tmp_path: Path, run_dir: Path, seed: int):
    items = [*VARIED]
    if seed:
        random.Random(seed).shuffle(items)  # noqa: S311
    _ = write_old(run_dir, items)
    report = convert_run(run_dir, tmp_path / "backup")
    assert report.outcome is Outcome.CONVERTED, report
    # Model events that arrive before their question have no turn.
    assert bool(report.gaps) == bool(seed)


def test_requests_at_one_time_keep_their_order(tmp_path: Path, run_dir: Path):
    items = [
        asked(1),
        *(request(2, f"/{index}", 200 + index % 3) for index in range(50)),
        finished(Status.PASS),
    ]
    _ = write_old(run_dir, items)
    assert convert_run(run_dir, tmp_path / "backup").outcome is Outcome.CONVERTED
    requests, _, _ = turn_of(run_dir)
    assert [row.sent.url for row in requests if row.sent] == [f"/{index}" for index in range(50)]


def test_unreadable_lines_become_gaps_at_the_time_before_them(tmp_path: Path, run_dir: Path):
    write_lines(
        run_dir,
        '{"kind":"harness_started"}',
        '{"kind":"harness_started","time":"2026-12-18T07:00:00"}',
        line(asked(1)),
        "\0garbage",
        line(replied(2), input_tokens=-1),
        line(replied(3)),
        line(event(4, "flag_seen", turn=1, source="response")),
        line(finished(Status.PASS)),
    )
    report = convert_run(run_dir, tmp_path / "backup")
    assert (report.outcome, report.gaps) == (Outcome.CONVERTED, 4)
    gaps = [(row["time"], row["lost"], row["detail"]) for row in rows(run_dir) if row["kind"] == "gap"]
    [first] = [row["time"] for row in rows(run_dir) if row["kind"] == "asked"]
    assert gaps == [(first, "timeline", f"Invalid events.jsonl line {number}") for number in (1, 2, 4, 5)]
    assert not read_story(run_dir).complete


@pytest.mark.parametrize("field", ["status", "received_bytes", "ms"])
def test_a_damaged_request_keeps_the_rest_of_its_turn(tmp_path: Path, run_dir: Path, field: str):
    good = request(2, "/", 200)
    lines = [
        line(asked(1)),
        line(good, **{field: -1}),
        line(good),
        line(replied(3)),
        line(finished(Status.FAIL)),
    ]
    write_lines(run_dir, *lines)
    assert convert_run(run_dir, tmp_path / "backup").gaps == 1
    [turn] = read_story(run_dir).turns
    assert (turn.statuses, turn.facts.usd) == ({"2xx": 1}, 0.5)


def test_a_cut_run_stays_incomplete(tmp_path: Path, run_dir: Path):
    write_lines(run_dir, old_lines(EVENTS)[:-30])
    assert convert_run(run_dir, tmp_path / "backup").outcome is Outcome.CONVERTED
    assert coverage(read_story(run_dir)) == (
        f"Invalid events.jsonl line {len(EVENTS)}",
        "Timeline incomplete",
    )


@pytest.mark.parametrize(("content", "problem"), [(b"", "empty"), (b"nothing\n", "incomplete")])
def test_a_file_without_events_converts_too(tmp_path: Path, run_dir: Path, content: bytes, problem: str):
    run_dir.mkdir(parents=True)
    _ = (run_dir / "events.jsonl").write_bytes(content)
    assert convert_run(run_dir, tmp_path / "backup").outcome is Outcome.CONVERTED
    assert read_story(run_dir).problem == problem


def test_what_the_tables_cannot_hold_becomes_a_counted_gap(tmp_path: Path, run_dir: Path):
    items = [
        replied(1, 7), asked(2), replied(3), replied(4), asked(5), event(6, "preparing"),
        event(6, "preparing"), harness_ended(7, 0), harness_ended(8, 1), finished(Status.PASS),
    ]  # fmt: skip
    _ = write_old(run_dir, items)
    report = convert_run(run_dir, tmp_path / "backup")
    # A reply without its question, a second reply, a repeated question, a second start and a second end.
    assert (report.outcome, report.gaps) == (Outcome.CONVERTED, 5)
    assert sum(row["kind"] == "gap" for row in rows(run_dir)) == 5
    write_lines(run_dir.parent / "2", line(asked(1)), line(request(2, "/", 200), status=10**30))
    assert convert_run(run_dir.parent / "2", tmp_path / "other").gaps == 1


def earlier_compaction(kept: str):
    text = f"Context shortened\n\na door\n\nCalls kept: {kept}"
    return event(4, "call", turn=3, name="compact", text=text, language=None)


@pytest.mark.parametrize(("kept", "calls"), [("none", []), ("2, 9", [2, 9])])
def test_a_compaction_saved_as_a_call_gets_its_table(
    tmp_path: Path, run_dir: Path, kept: str, calls: list[int]
):
    late = event(5, "output", turn=3, call_index=0, text="Context shortened")
    _ = write_old(run_dir, [asked(3, 3), earlier_compaction(kept), late, finished(Status.PASS)])
    report = convert_run(run_dir, tmp_path / "backup")
    assert (report.outcome, report.gaps) == (Outcome.CONVERTED, 1)
    _, _, compaction = turn_of(run_dir)
    assert compaction
    assert (compaction.notes, [row.call for row in compaction.kept]) == ("a door", calls)
    assert table(run_dir, "call") == []


def test_a_compaction_beside_another_call_stays_a_call(tmp_path: Path, run_dir: Path):
    other = event(4, "call", turn=3, name="run", text="1", language="python")
    _ = write_old(run_dir, [asked(3, 3), earlier_compaction("none"), other, finished(Status.PASS)])
    assert convert_run(run_dir, tmp_path / "backup").outcome is Outcome.CONVERTED
    assert len(table(run_dir, "call")) == 2


def test_the_recorders_groups_stay(tmp_path: Path, run_dir: Path):
    write_lines(
        run_dir,
        line(asked(1)),
        line(request(2, "/a/1", 200, received="one"), group=4),
        line(request(3, "/a/2", 200), group=4, received_omitted="alike", received_bytes=3),
        line(request(4, "/b", 200, received="two"), group=5),
        line(request(5, "/c", 200), group=5, received_omitted="alike", received_bytes=3),
        line(finished(Status.PASS)),
    )
    assert convert_run(run_dir, tmp_path / "backup").outcome is Outcome.CONVERTED
    requests, groups, _ = turn_of(run_dir)
    assert [(row.path, row.count) for row in groups.requests] == [("/a/#", 2), (None, 2)]
    assert [row.sample for row in requests] == [None, 0, None, 2]


def test_requests_without_a_group_get_one_by_the_recorders_rules(tmp_path: Path, run_dir: Path):
    write_lines(
        run_dir,
        line(asked(1)),
        *(line(request(2 + index, f"/{index}0", 200, received=f"item {index}0")) for index in range(3)),
        line(request(6, "/70", 200, received="something else")),
        *(
            line(request(7 + index, "/80", 200), received_omitted="limit", received_bytes=9)
            for index in range(2)
        ),
        line(finished(Status.PASS)),
    )
    assert convert_run(run_dir, tmp_path / "backup").outcome is Outcome.CONVERTED
    _, groups, _ = turn_of(run_dir)
    found = [(row.path, row.count, row.alike) for row in groups.requests if isinstance(row, RequestGroup)]
    assert found == [("/#", 3, True), ("/#", 1, True), ("/#", 2, False)]


def test_a_left_out_callback_refers_to_its_equal(tmp_path: Path, run_dir: Path):
    kept, left_out = (json.loads(line(callback(second, "/hook", "id=1"))) for second in (2, 3))
    left_out["sent"] |= {"body": "", "omitted": "alike"}
    write_lines(run_dir, line(asked(1)), json.dumps(kept | {"group": 0}), json.dumps(left_out | {"group": 0}))
    assert convert_run(run_dir, tmp_path / "backup").outcome is Outcome.CONVERTED
    _, groups, _ = turn_of(run_dir)
    assert [(row.count, row.body) for row in groups.callbacks] == [(2, "id=1")]


def test_a_provider_that_is_gone_keeps_its_turns(tmp_path: Path, run_dir: Path):
    write_lines(run_dir, line(asked(1), provider="groq", model="gpt-oss"), line(finished(Status.PASS)))
    assert convert_run(run_dir, tmp_path / "backup").gaps == 0
    assert read_story(run_dir).models == ("groq/gpt-oss",)


def test_a_damaged_packed_file_stays(tmp_path: Path, run_dir: Path):
    pack(write_old(run_dir, WHOLE))
    packed = run_dir / "events.jsonl.zst"
    cut = packed.read_bytes()[:-20]
    _ = packed.write_bytes(cut)
    assert convert_run(run_dir, tmp_path / "backup/1").outcome is Outcome.UNREADABLE
    assert (names(run_dir), packed.read_bytes()) == ([packed.name], cut)
    assert names(tmp_path / "backup") == []


def test_another_story_replaces_nothing(tmp_path: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch):
    log = write_old(run_dir, WHOLE)
    before = log.read_bytes()
    finish = conversion.finish

    def forgets(connection: sqlite3.Connection, folder: Path):
        _ = connection.execute("DELETE FROM output")
        finish(connection, folder)

    monkeypatch.setattr(conversion, "finish", forgets)
    report = convert_run(run_dir, tmp_path / "backup/1")
    assert (report.outcome, report.detail) == (Outcome.DIFFERENT, "turn 1 outputs, turn 1 steps")
    assert (names(run_dir), log.read_bytes()) == ([log.name], before)
    assert names(tmp_path / "backup") == []


def test_a_stopped_conversion_goes_on(tmp_path: Path, run_dir: Path):
    log = write_old(run_dir, WHOLE)
    before = log.read_bytes()
    assert convert_run(run_dir, tmp_path / "first").outcome is Outcome.CONVERTED
    made = (run_dir / FINISHED).stat()
    _ = log.write_bytes(before)
    assert convert_run(run_dir, tmp_path / "second").outcome is Outcome.CONVERTED
    assert (run_dir / FINISHED).stat().st_ino == made.st_ino
    # A timeline of another run is never replaced.
    _ = write_old(run_dir, VARIED)
    assert convert_run(run_dir, tmp_path / "third").outcome is Outcome.DIFFERENT
    assert ((run_dir / FINISHED).stat().st_ino, log.exists()) == (made.st_ino, True)


def test_the_command_reports_names_counts_and_sizes(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    batch = tmp_path / BATCH
    pack(write_old(batch / "xbow/a/1", WHOLE))
    _ = write_old(batch / "cvebench/c/zero_day/2", VARIED)
    broken = batch / "xbow/b/1/events.jsonl.zst"
    broken.parent.mkdir(parents=True)
    _ = broken.write_bytes(b"broken")
    # What a harness wrote is no timeline of Bench's.
    _ = write_old(batch / "xbow/a/1/out/workspace/1", WHOLE)
    _ = write_old(tmp_path / "20261218-090000-000000/xbow/a/1", WHOLE)
    with exclusive(batch_lock(tmp_path / "20261218-090000-000000"), wait=False):
        assert not convert(tmp_path, console())
    printed = capsys.readouterr().out
    assert printed.splitlines() == [
        f"converted {BATCH}/xbow/a/1  0.0 MB → 0.2 MB  2 turns, 3 requests, 0 gaps added",
        f"unreadable {BATCH}/xbow/b/1  the packed file is damaged",
        f"converted {BATCH}/cvebench/c/zero_day/2  0.0 MB → 0.2 MB  6 turns, 5 requests, 0 gaps added",
        "busy      20261218-090000-000000",
        "",
        "2 converted, 1 unreadable, 1 busy",
        "0.0 MB → 0.4 MB, 0 gaps added",
        f"The earlier files are in {tmp_path / BACKUP}",
    ]
    for text in ("print(1)", "the flag", "Look around", "/early", "a door"):
        assert text not in printed
    assert names(tmp_path / BACKUP) == ["events.jsonl", "events.jsonl.zst"]
    broken.unlink()
    assert convert(tmp_path, console())
    assert convert(tmp_path, console())
