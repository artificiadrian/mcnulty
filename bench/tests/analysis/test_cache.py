import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from pydantic import ValidationError
from timelines import BATCH, asked, request, result

from bench.analysis import timelines
from bench.dashboard.library import Library
from bench.locks import batch_lock, exclusive
from bench.saved.archive import pack, packed
from bench.saved.attempts import Unfinished
from bench.saved.batches import attempt_folder, save_summary
from bench.verdicts import Status


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch):
    """The attempt folders whose timelines were read in full."""
    folders: list[Path] = []
    read = timelines.read_story

    def counted(folder: Path):
        folders.append(folder)
        return read(folder)

    monkeypatch.setattr(timelines, "read_story", counted)
    return folders


def test_an_unchanged_timeline_is_read_once(library: Library, reads: list[Path]):
    source = library.root / BATCH / "xbow/a/1/events.jsonl"
    assert library.run(BATCH, "xbow/a", 1)
    assert library.batch(BATCH, None)
    assert library.find_turn(BATCH, "xbow/a", 1, 1)
    assert reads == [source.parent]
    other = source.with_suffix(".tmp")
    _ = other.write_bytes(source.read_bytes().replace(b"oops", b"else"))
    _ = other.replace(source)
    first = library.find_turn(BATCH, "xbow/a", 1, 1)
    assert first
    assert first.requests[1].received == "else"
    with source.open("a", encoding="utf-8") as file:
        print(request(8, "/append", 404).model_dump_json(), file=file)
    run = library.run(BATCH, "xbow/a", 1)
    assert run
    assert run.run.facts.client_errors == 1


def test_a_scan_of_many_runs_leaves_the_open_run_in_memory(library: Library, reads: list[Path]):
    folder = library.root / BATCH
    source = folder / "xbow/a/1/events.jsonl"
    rows = [result(f"xbow/a{i}", Status.PASS) for i in range(2 * timelines.STORIES)]
    for row in rows:
        path = attempt_folder(folder, row.planned)
        path.mkdir(parents=True)
        _ = (path / "events.jsonl").write_bytes(source.read_bytes())
    save_summary(folder, [result("xbow/a", Status.PASS), *rows])
    assert library.run(BATCH, "xbow/a", 1)
    assert library.batch(BATCH, None)
    reads.clear()
    assert library.run(BATCH, "xbow/a", 1)
    assert library.batch(BATCH, None)
    assert reads == []


def test_only_the_versions_used_last_stay_in_memory(tmp_path: Path):
    source = timelines.Source(inode=1, size=1, modified=1, changed=1)
    first, second, third = (timelines.Version(tmp_path / name, source) for name in "abc")
    recent = timelines.Recent[str](2)
    _ = recent.keep(first, "a")
    _ = recent.keep(second, "b")
    assert recent.get(first) == "a"
    _ = recent.keep(third, "c")
    assert [recent.get(version) for version in (first, second, third)] == ["a", None, "c"]


def test_summary_refresh_invalidates_a_cached_story(library: Library):
    path = library.root / BATCH / "xbow/a/1/events.jsonl"
    assert library.find_turn(BATCH, "xbow/a", 1, 2)
    _ = path.write_text(asked(1).model_dump_json(), encoding="utf-8")
    batch = library.batch(BATCH, None)
    assert batch
    assert batch.runs[0].facts.turns == 1
    assert library.find_turn(BATCH, "xbow/a", 1, 2) is None


@pytest.mark.parametrize("replace", [False, True])
def test_a_slow_scan_agrees_with_a_detail_read_meanwhile(
    library: Library, monkeypatch: pytest.MonkeyPatch, *, replace: bool
):
    snapshot = library.find(BATCH)
    assert snapshot
    row = snapshot.rows[0]
    cache = library.timelines
    read = timelines.read_story
    parsed, resume = Event(), Event()

    def delayed(folder: Path):
        story = read(folder)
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
        assert scan.result() == current.facts
    assert len(current.story.turns) == current.facts.digest.turns == (1 if replace else 2)
    assert cache.summary(snapshot, row) == current.facts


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


def test_a_restart_reads_the_saved_digest(library: Library, reads: list[Path]):
    before = library.batch(BATCH, None)
    run_dir = library.root / BATCH / "xbow/a/1"
    assert (run_dir / timelines.DIGEST).is_file()
    assert sorted(path.name for path in run_dir.iterdir()) == ["digest.json", "events.jsonl"]
    snapshot = library.find(BATCH)
    assert snapshot
    facts = library.timelines.summary(snapshot, snapshot.rows[0])
    assert facts.models == ("openai/sample",)

    reads.clear()
    restarted = Library(library.root)
    assert restarted.batch(BATCH, None) == before
    assert restarted.timelines.summary(snapshot, snapshot.rows[0]) == facts
    assert run_dir not in reads


@pytest.mark.parametrize("change", ["timeline", "code", "format", "damage"])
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
    elif change == "format":
        older = json.loads(saved)
        older["facts"] |= older["facts"].pop("digest") | {"repeated": 0}
        _ = (run_dir / timelines.DIGEST).write_text(json.dumps(older), encoding="utf-8")
    else:
        _ = (run_dir / timelines.DIGEST).write_bytes(saved[:50])
    batch = Library(library.root).batch(BATCH, None)
    assert batch
    assert batch.runs[0].facts.turns == turns
    if change in ("format", "damage"):
        assert (run_dir / timelines.DIGEST).read_bytes() == saved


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

    def changing(folder: Path):
        story = read(folder)
        with (folder / "events.jsonl").open("a", encoding="utf-8") as file:
            print(asked(9).model_dump_json(), file=file)
        return story

    cache = library.timelines
    with monkeypatch.context() as patch:
        patch.setattr(timelines, "read_story", changing)
        assert cache.summary(snapshot, row).digest.coverage == ("Timeline unreadable",)
    assert not (snapshot.folder / row.planned.id / timelines.DIGEST).exists()
    reading = cache.detail(snapshot, row)
    assert len(reading.story.turns) == reading.facts.digest.turns == 4


def test_cached_turns_are_immutable(library: Library):
    saved = library.attempt(BATCH, "xbow/a", 1)
    assert saved
    reading = saved.reading
    story = reading.story
    turn = story.turns[0]
    assert isinstance(story.turns, tuple)
    assert isinstance(turn.steps, tuple)
    assert isinstance(reading.facts.digest.coverage, tuple)
    with pytest.raises(ValidationError, match="frozen"):
        turn.steps[0].output = "changed"
