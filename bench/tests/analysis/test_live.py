"""Reads of a timeline while Bench writes it."""

import os
import signal
import subprocess
import sys
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import NamedTuple

import pytest
from timelines import (
    EVENTS,
    VARIED,
    Item,
    Recording,
    asked,
    callback,
    event,
    found,
    harness_ended,
    opened,
    record,
    request,
    requests,
    result,
    rows,
)

from bench.analysis import timelines
from bench.analysis.database import Database, open_timeline
from bench.analysis.exchanges import list_requests
from bench.analysis.opened import Opened, read_steps
from bench.analysis.timelines import Following, News, read_story
from bench.capture.layout import FINISHED, LIVE
from bench.dashboard.library import Library
from bench.locks import batch_lock, exclusive
from bench.saved.batches import save_summary
from bench.verdicts import Status

NAMES = ("20000102-030000-000001", "20000102-030000-000002")
TASK = "drost/example"


class Page(NamedTuple):
    """What a page keeps of a live run."""

    turns: dict[int, object]
    traffic: dict[object, object]

    def take(self, news: News):
        if news.whole:
            self.turns.clear()
            self.traffic.clear()
        self.turns.update((turn.facts.number, turn) for turn in news.turns)
        self.traffic.update((part.time, part) for part in news.traffic)


def urls(database: Database, turn: Opened):
    return [row.sent.url for row in list_requests(database, turn) if row.sent]


def follow(folder: Path, following: Following):
    with open_timeline(folder) as database:
        return following.advance(database)


def test_changes_add_up_to_the_whole_run(tmp_path: Path):
    recording, following = Recording(tmp_path), Following(0)
    page, version, sizes = Page({}, {}), None, list[int]()
    for item in VARIED:
        _ = recording.put(item)
        reading = follow(tmp_path, following)
        news = reading.since(version)
        page.take(news)
        sizes.append(len(news.turns))
        assert reading.marks
        version = reading.marks.version
        assert list(page.turns.values()) == list(reading.story.turns)
        assert sorted(page.traffic.values(), key=str) == sorted(reading.story.traffic, key=str)
    # Only the last event but one closes the run, and with it changes a turn that had nothing new.
    assert max(sizes) <= 3
    assert not follow(tmp_path, following).since(version).turns


@pytest.mark.parametrize("version", [None, "", "x", "0-5", "-", "{name}-", "{name}-x"])
def test_a_page_with_an_unknown_version_gets_the_whole_run(tmp_path: Path, version: str | None):
    _ = Recording(tmp_path).put(*EVENTS)
    reading = follow(tmp_path, Following(0))
    assert reading.marks
    news = reading.since(version and version.format(name=reading.marks.name))
    assert (news.whole, news.turns) == (True, reading.story.turns)


def test_longer_slices_replace_the_ones_a_page_has(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("bench.analysis.traffic.TRAFFIC_SLICES", 10)
    recording, following = Recording(tmp_path), Following(0)
    _ = recording.put(asked(0), request(1, "/", 200), request(2, "/", 200))
    first = found(follow(tmp_path, following).marks)
    _ = recording.put(request(300, "/", 200))
    later = follow(tmp_path, following)
    assert later.since(first.version).whole
    assert sum(part.requests for part in later.story.traffic) == 3


def save_live(root: Path, names: Iterable[str] = NAMES):
    recordings: list[Recording] = []
    for name in names:
        recordings.append(Recording(root / name / TASK / "1"))
        save_summary(root / name, [result(TASK, Status.INCOMPLETE)])
    return recordings


def test_a_live_page_asks_for_changes_until_the_run_ends(tmp_path: Path):
    [recording] = save_live(tmp_path, NAMES[:1])
    library = Library(tmp_path)
    with exclusive(batch_lock(tmp_path / NAMES[0]), wait=True):
        _ = recording.put(*EVENTS)
        first = found(library.run(NAMES[0], TASK, 1))
        assert (first.whole, len(first.timeline)) == (True, 2)
        _ = recording.put(callback(6.5, "/late"))
        second = found(library.run(NAMES[0], TASK, 1, first.version))
        assert (second.whole, [turn.facts.number for turn in second.timeline]) == (False, [2])
        assert found(second.run.facts).turns == 2
        assert [part.callbacks for part in second.traffic] == [1]
        third = found(library.run(NAMES[0], TASK, 1, second.version))
        assert (third.timeline, third.traffic, third.version) == ((), (), second.version)
        # Another server, or one that has started again, knows nothing of this version.
        assert found(Library(tmp_path).run(NAMES[0], TASK, 1, second.version)).whole
        recording.timeline.finish()
        ended = found(library.run(NAMES[0], TASK, 1, second.version))
        assert (ended.whole, len(ended.timeline), ended.version) == (True, 2, None)


def test_an_opened_turn_stays_as_its_page_has_it(tmp_path: Path):
    """Also when another live run was read since, and after more of its own rows came."""
    first, second = save_live(tmp_path)
    with (
        exclusive(batch_lock(tmp_path / NAMES[0]), wait=True),
        exclusive(batch_lock(tmp_path / NAMES[1]), wait=True),
    ):
        library = Library(tmp_path)
        _ = first.put(asked(1), request(2, "/a", 200, received="test"))
        _ = second.put(asked(1))
        shown = found(library.run(NAMES[0], TASK, 1)).timeline[0].revision
        _ = found(library.run(NAMES[1], TASK, 1))
        late = event(2, "call", turn=1, name="run", text="pass", language="python")
        _ = first.put(late, request(1.5, "/b", 200), asked(1.8, 2))
        with library.open_turn(NAMES[0], TASK, 1, 1, shown) as turn:
            assert (read_steps(turn.database, turn.turn), urls(turn.database, turn.turn)) == ((), ["/a"])
        latest = found(library.run(NAMES[0], TASK, 1)).timeline[0].revision
        with library.open_turn(NAMES[0], TASK, 1, 1, latest) as turn:
            assert urls(turn.database, turn.turn) == ["/b"]
            assert len(read_steps(turn.database, turn.turn)) == 1


def test_a_new_timeline_in_the_same_place_is_read_from_its_start(tmp_path: Path):
    [recording] = save_live(tmp_path, NAMES[:1])
    library = Library(tmp_path)
    with exclusive(batch_lock(tmp_path / NAMES[0]), wait=True):
        _ = recording.put(*EVENTS)
        first = found(library.run(NAMES[0], TASK, 1))
        recording.timeline.close()
        for path in recording.timeline.folder.iterdir():
            path.unlink()
        _ = Recording(recording.timeline.folder).put(asked(1))
        again = found(library.run(NAMES[0], TASK, 1, first.version))
        assert (again.whole, len(again.timeline)) == (True, 1)


def test_the_end_of_a_run_between_two_looks_at_its_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The live file was found, and Bench finishes the run before it is opened."""
    recording = Recording(tmp_path)
    _ = recording.put(*EVENTS)
    locate = timelines.locate

    def late(run_dir: Path):
        path = locate(run_dir)
        recording.timeline.finish()
        return path

    monkeypatch.setattr("bench.analysis.database.locate", late)
    if sys.platform != "win32":
        # A reader that opened it still reads the unlinked file, or finds none.
        try:
            assert len(read_story(tmp_path).turns) == 2
        except FileNotFoundError:
            assert (tmp_path / FINISHED).exists()


WRITER = """
import sys
from pathlib import Path
from timelines import Recording, asked, event, request
recording = Recording(Path(sys.argv[1]))
recording.put(asked(0))
print("ready", flush=True)
for number in range(1, 10**9):
    recording.put(request(number / 1000, f"/{number}", 200, received="x" * 500))
    print(number, flush=True)
"""


def test_a_killed_run_keeps_all_that_was_written(tmp_path: Path):
    with subprocess.Popen(
        [sys.executable, "-c", WRITER, str(tmp_path)],
        stdout=subprocess.PIPE,
        text=True,
        env=os.environ | {"PYTHONPATH": str(Path(__file__).parents[1])},
    ) as process:
        assert process.stdout
        assert process.stdout.readline() == "ready\n"
        told = 0
        while told < 700:
            told = int(process.stdout.readline())
        process.send_signal(signal.SIGKILL)
        rest = process.stdout.read().splitlines()
    told = int(rest[-1]) if rest else told
    [turn] = read_story(tmp_path).turns
    assert told <= turn.statuses["2xx"] <= told + 1
    # Reading leaves the file as it was, so nothing of it is lost later either.
    assert (tmp_path / LIVE).exists()
    assert [row.url for row in requests(tmp_path)[0][:told]] == [
        f"/{number}" for number in range(1, told + 1)
    ]


def test_dashboards_read_while_a_run_is_written(tmp_path: Path):
    [recording] = save_live(tmp_path, NAMES[:1])
    count, stopped = 3000, Event()

    def watch(library: Library):
        version, seen = None, 0
        while True:
            last = stopped.is_set()
            run = found(library.run(NAMES[0], TASK, 1, version))
            facts = found(run.run.facts)
            assert facts.problem is None
            assert facts.requests >= seen
            version, seen = run.version, facts.requests
            if last:
                return seen

    with (
        exclusive(batch_lock(tmp_path / NAMES[0]), wait=True),
        ThreadPoolExecutor(max_workers=4) as pool,
    ):
        _ = recording.put(asked(0))
        watching = [pool.submit(watch, Library(tmp_path)) for _ in range(2)]
        shared = Library(tmp_path)
        watching += [pool.submit(watch, shared) for _ in range(2)]
        try:
            for number in range(count):
                assert recording.put(request(number / 1000, "/", 200))
        finally:
            stopped.set()
        assert [found.result() for found in watching] == [count] * 4
        recording.timeline.finish()
        run = found(shared.run(NAMES[0], TASK, 1))
    assert found(run.run.facts).requests == count


def test_a_finished_timeline_is_one_plain_file(tmp_path: Path):
    recording = Recording(tmp_path)
    _ = recording.put(*VARIED)
    before = rows(tmp_path)
    with open_timeline(tmp_path) as database:
        # A dashboard that has the live file open must not stop the end of the run.
        recording.timeline.finish()
        assert list(database.numbers("SELECT count(*) FROM turn")) == [(6,)]
    assert [path.name for path in tmp_path.iterdir()] == [FINISHED]
    assert rows(tmp_path) == before
    with open_timeline(tmp_path) as database:
        assert [tuple(row) for row in database.connection.execute("PRAGMA journal_mode")] == [("delete",)]
    assert [path.name for path in tmp_path.iterdir()] == [FINISHED]


def test_a_turn_counts_traffic_by_time_across_a_late_question():
    items: list[Item] = [asked(1), request(2, "/a", 200), request(4, "/b", 200), asked(5, 2), asked(3, 3)]
    for number, url in ((1, "/a"), (2, None), (3, "/b")):
        with opened(items, number) as (database, turn):
            assert urls(database, turn) == ([url] if url else [])


def test_the_live_file_stays_when_it_cannot_be_finished(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    recording = Recording(tmp_path)
    _ = recording.put(*EVENTS, harness_ended(7, 0))
    monkeypatch.setattr("bench.capture.timeline.check_copy", fail)
    before = rows(tmp_path)
    recording.timeline.finish()
    assert not (tmp_path / FINISHED).exists()
    assert rows(tmp_path) == before
    assert recording.timeline.closed


def fail(*_args: object):
    raise OSError


def test_a_finished_file_replaces_a_leftover_of_an_earlier_try(tmp_path: Path):
    _ = (tmp_path / "timeline.tmp.db").write_bytes(b"cut")
    assert record(tmp_path, EVENTS).exists()
    assert [path.name for path in tmp_path.iterdir()] == [FINISHED]
