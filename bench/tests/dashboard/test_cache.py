from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from pydantic import ValidationError
from timelines import BATCH, asked, request, result

from bench.archive import pack, packed
from bench.attempts import Unfinished
from bench.dashboard import timelines
from bench.dashboard.library import Library
from bench.locks import batch_lock, exclusive
from bench.results import attempt_folder, save_summary
from bench.suites.base import Status


def test_story_cache_reuses_then_replaces(library: Library, monkeypatch: pytest.MonkeyPatch):
    paths: list[Path] = []
    read = timelines.read_story

    def counted(folder: Path, *, live: bool):
        paths.append(folder)
        return read(folder, live=live)

    monkeypatch.setattr(timelines, "read_story", counted)
    folder = library.root / BATCH
    source = folder / "xbow/a/1/events.jsonl"
    assert library.run(BATCH, "xbow/a", 1)
    assert library.batch(BATCH, None)
    assert library.find_turn(BATCH, "xbow/a", 1, 1)
    assert paths == [source.parent]
    other = source.with_suffix(".tmp")
    _ = other.write_bytes(source.read_bytes().replace(b"oops", b"else"))
    _ = other.replace(source)
    first = library.find_turn(BATCH, "xbow/a", 1, 1)
    assert first
    assert first.requests[1].received == "else"
    with source.open("a", encoding="utf-8") as file:
        print(request(8, "/append", 404).model_dump_json(), file=file)
    assert library.run(BATCH, "xbow/a", 1)
    assert paths == [source.parent] * 3
    rows = [result(f"xbow/a{i}", Status.PASS) for i in range(12)]
    for row in rows:
        path = attempt_folder(folder, row.planned)
        path.mkdir(parents=True)
        _ = (path / "events.jsonl").write_bytes(source.read_bytes())
    save_summary(folder, rows)
    assert library.batch(BATCH, None)
    assert len(library.timelines.stories) == 1
    assert len(paths) == 15
    for row in rows:
        assert library.run(BATCH, row.planned.task, 1)
    assert len(library.timelines.stories) == 8
    reads = len(paths)
    assert library.batch(BATCH, None)
    assert len(paths) == reads
    assert library.run(BATCH, rows[0].planned.task, 1)
    assert len(paths) == reads + 1


def test_summary_refresh_invalidates_a_cached_story(library: Library):
    path = library.root / BATCH / "xbow/a/1/events.jsonl"
    assert library.find_turn(BATCH, "xbow/a", 1, 2)
    _ = path.write_text(asked(1).model_dump_json(), encoding="utf-8")
    batch = library.batch(BATCH, None)
    assert batch
    assert batch.runs[0].facts.turns == 1
    assert library.find_turn(BATCH, "xbow/a", 1, 2) is None


def test_scan_eviction_preserves_open_stories(library: Library, monkeypatch: pytest.MonkeyPatch):
    assert timelines.SUMMARY_LIMIT == 4096
    monkeypatch.setattr(timelines, "SUMMARY_LIMIT", 3)
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    cache = library.timelines
    reading = cache.detail(snapshot, row)
    for i in range(5):
        other = result(f"xbow/a{i}", Status.PASS)
        folder = attempt_folder(snapshot.folder, other.planned)
        folder.mkdir(parents=True)
        _ = (folder / "events.jsonl").write_text(asked(1).model_dump_json(), encoding="utf-8")
        assert cache.summary(snapshot, other).turns == 1
    assert len(cache.summaries) == 3
    assert len(cache.stories) == 1
    assert cache.detail(snapshot, row) is reading
    assert cache.summary(snapshot, row) is reading.facts


@pytest.mark.parametrize("replace", [False, True])
def test_slow_scan_uses_the_concurrent_detail_digest(
    library: Library, monkeypatch: pytest.MonkeyPatch, *, replace: bool
):
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    cache = library.timelines
    read = timelines.read_story
    parsed, resume = Event(), Event()

    def delayed(folder: Path, *, live: bool):
        story = read(folder, live=live)
        if not parsed.is_set():
            parsed.set()
            assert resume.wait(5)
        return story

    monkeypatch.setattr(timelines, "read_story", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        scan = pool.submit(cache.summary, snapshot, row)
        try:
            assert parsed.wait(5)
            if replace:
                path = attempt_folder(snapshot.folder, row.planned) / "events.jsonl"
                _ = path.write_text(asked(1).model_dump_json(), encoding="utf-8")
            current = cache.detail(snapshot, row)
        finally:
            resume.set()
        assert scan.result() is current.facts
    assert len(current.story.turns) == current.facts.turns == (1 if replace else 2)
    assert cache.summary(snapshot, row) is current.facts


def test_packed_timelines_read_the_same(library: Library):
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    before = library.timelines.detail(snapshot, row)
    log = snapshot.folder / row.planned.id / "events.jsonl"
    pack(log)
    assert not log.exists()
    assert library.timelines.detail(snapshot, row) == before
    # The page can hold a live snapshot from just before the attempt ended.
    live = replace(snapshot, live=True)
    unfinished = Unfinished(row.planned)
    assert library.timelines.detail(live, unfinished) == before


@pytest.mark.parametrize("damage", [b"not zstd", None])
def test_a_damaged_packed_timeline_is_reported(library: Library, damage: bytes | None):
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    log = snapshot.folder / row.planned.id / "events.jsonl"
    pack(log)
    copy = packed(log)
    _ = copy.write_bytes(copy.read_bytes()[:-8] if damage is None else damage)
    assert library.timelines.detail(snapshot, row).story.coverage == ("Timeline unreadable",)


def test_a_restart_reads_the_saved_digest(library: Library, monkeypatch: pytest.MonkeyPatch):
    before = library.batch(BATCH, None)
    run_dir = library.root / BATCH / "xbow/a/1"
    assert (run_dir / timelines.DIGEST).is_file()
    assert sorted(path.name for path in run_dir.iterdir()) == ["digest.json", "events.jsonl"]
    snapshot = library.find(BATCH)
    assert snapshot
    facts = library.timelines.summary(snapshot, snapshot.rows[0])
    # The page's answers leave these out, but a comparison needs them.
    assert facts.models == ("openai/sample",)

    reads: list[Path] = []
    read = timelines.read_story

    def counted(folder: Path, *, live: bool):
        reads.append(folder)
        return read(folder, live=live)

    monkeypatch.setattr(timelines, "read_story", counted)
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
    saved = (run_dir / timelines.DIGEST).read_bytes()
    turns = 2
    if change == "timeline":
        with (run_dir / "events.jsonl").open("a", encoding="utf-8") as file:
            print(asked(9, 3).model_dump_json(), file=file)
        turns = 3
    elif change == "code":
        monkeypatch.setattr(timelines, "digest_code", lambda: "other")
    else:
        _ = (run_dir / timelines.DIGEST).write_bytes(saved[:50])
    batch = Library(library.root).batch(BATCH, None)
    assert batch
    assert batch.runs[0].facts.turns == turns
    assert (run_dir / timelines.DIGEST).read_bytes() != saved[:50]


def test_a_live_attempt_saves_no_digest(library: Library):
    save_summary(library.root / BATCH, [result("xbow/a", Status.INCOMPLETE)])
    with exclusive(batch_lock(library.root / BATCH), wait=True):
        assert library.batch(BATCH, None)
        assert library.run(BATCH, "xbow/a", 1)
    assert not (library.root / BATCH / "xbow/a/1" / timelines.DIGEST).exists()


def test_unstable_reads_never_enter_the_cache(library: Library, monkeypatch: pytest.MonkeyPatch):
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    read = timelines.read_story

    def changing(folder: Path, *, live: bool):
        story = read(folder, live=live)
        with (folder / "events.jsonl").open("a", encoding="utf-8") as file:
            print(asked(9).model_dump_json(), file=file)
        return story

    cache = library.timelines
    with monkeypatch.context() as patch:
        patch.setattr(timelines, "read_story", changing)
        assert cache.summary(snapshot, row).coverage == ("Timeline unreadable",)
        assert not cache.summaries
        assert not cache.stories
    reading = cache.detail(snapshot, row)
    assert len(reading.story.turns) == reading.facts.turns == 4


def test_cached_turns_are_immutable(library: Library):
    saved = library.attempt(BATCH, "xbow/a", 1)
    assert saved
    reading = saved.reading
    story = reading.story
    turn = story.turns[0]
    assert isinstance(story.turns, tuple)
    assert isinstance(turn.steps, tuple)
    assert isinstance(reading.facts.coverage, tuple)
    with pytest.raises(ValidationError, match="frozen"):
        turn.steps[0].output = "changed"
