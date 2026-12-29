import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import sleep

import pytest
from tasks import CODE, SETUP, task
from timelines import BATCH, OLDER, VARIED, asked, found, request, result

from bench import batch as batches
from bench.analysis import timelines
from bench.analysis.digest import run_facts
from bench.analysis.story import tell
from bench.dashboard.library import Library
from bench.locks import batch_lock, exclusive
from bench.saved.archive import pack, packed
from bench.saved.attempts import Planned, Unfinished
from bench.saved.batches import Batch, attempt_folder, save_summary
from bench.suites.suite import Task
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
    first = found(library.find_turn(BATCH, "xbow/a", 1, 1))
    assert first.requests[1].received == "else"
    with source.open("a", encoding="utf-8") as file:
        print(request(8, "/append", 404).model_dump_json(), file=file)
    run = found(library.run(BATCH, "xbow/a", 1))
    assert found(run.run.facts).client_errors == 1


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


@pytest.mark.parametrize("replace", [False, True])
def test_a_slow_scan_agrees_with_a_detail_read_meanwhile(
    library: Library, monkeypatch: pytest.MonkeyPatch, *, replace: bool
):
    snapshot = found(library.find(BATCH))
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
    snapshot = found(library.find(BATCH))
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
    snapshot = found(library.find(BATCH))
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
    snapshot = found(library.find(BATCH))
    facts = library.timelines.summary(snapshot, snapshot.rows[0])
    assert facts.models == ("openai/sample",)

    reads.clear()
    restarted = Library(library.root)
    assert restarted.batch(BATCH, None) == before
    assert restarted.timelines.summary(snapshot, snapshot.rows[0]) == facts
    assert run_dir not in reads


@pytest.mark.parametrize("change", ["timeline", "version", "format", "damage"])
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
    elif change == "version":
        monkeypatch.setattr(timelines, "FACTS_VERSION", timelines.FACTS_VERSION + 1)
    elif change == "format":
        older = json.loads(saved)
        older["facts"] |= older["facts"].pop("digest") | {"repeated": 0}
        _ = (run_dir / timelines.DIGEST).write_text(json.dumps(older), encoding="utf-8")
    else:
        _ = (run_dir / timelines.DIGEST).write_bytes(saved[:50])
    batch = found(Library(library.root).batch(BATCH, None))
    assert found(batch.runs[0].facts).turns == turns
    if change in ("format", "damage"):
        assert (run_dir / timelines.DIGEST).read_bytes() == saved


@pytest.mark.usefixtures("no_docker")
def test_a_batch_works_out_the_facts_of_each_run_as_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reads: list[Path]
):
    def run_task(chosen: Task, planned: Planned, *_args: object, run_dir: Path, **_kwargs: object):
        run_dir.mkdir(parents=True)
        lines = [event.model_dump_json() for event in VARIED]
        _ = (run_dir / "events.jsonl").write_text("\n".join(lines), encoding="utf-8")
        return result(chosen.id, Status.PASS, planned.attempt)

    monkeypatch.setattr(batches, "run_task", run_task)
    tasks = [task("xbow", "a"), task("xbow", "b")]
    assert batches.run(tasks, Batch("image", (), 1, 1, 1), SETUP.models, tmp_path, CODE) == 0
    assert len(reads) == 2
    [folder] = (path for path in tmp_path.iterdir() if path.name != "locks")
    batch = found(Library(tmp_path, patience=0).batch(folder.name, None))
    assert [found(run.facts).turns for run in batch.runs] == [6, 6]
    assert len(reads) == 2


FACTS = Path(__file__).with_name("facts.json")


def test_other_facts_need_another_version():
    """Bench reads saved timelines again only when `FACTS_VERSION` changes. Raise it when this fails, unless
    it is already higher than in the last commit. The file is rewritten, so the change shows in the diff."""
    facts = run_facts(tell(VARIED)).model_dump(mode="json")
    text = json.dumps({"version": timelines.FACTS_VERSION, "facts": facts}, indent=2, sort_keys=True) + "\n"
    old = FACTS.read_text(encoding="utf-8") if FACTS.exists() else ""
    if text != old:
        _ = FACTS.write_text(text, encoding="utf-8")
    assert text == old, f"{FACTS} was stale and is rewritten"


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch):
    """Timelines are read only once this is set."""
    released = Event()
    read = timelines.read_story

    def delayed(folder: Path):
        assert released.wait(60)
        return read(folder)

    monkeypatch.setattr(timelines, "read_story", delayed)
    return released


def test_a_batch_opens_before_its_timelines_are_read(library: Library, held: Event):
    impatient = Library(library.root, patience=0)
    batch = found(impatient.batch(BATCH, OLDER))
    first, waiting = batch.runs
    assert (first.status, first.usd, first.seconds, first.facts) == ("pass", 1, 7, None)
    assert found(waiting.facts).coverage == ("Timeline missing",)
    assert batch.batch.scores[0].solved == 1
    assert batch.cost["xbow"].value == 1
    assert not batch.turns
    comparison = found(batch.comparison)
    assert (comparison.unread, comparison.turns) == (2, None)
    assert comparison.cost
    assert not any("Model" in line or "models" in line for line in comparison.conditions)

    held.set()
    patient = found(library.batch(BATCH, OLDER))
    for _ in range(600):
        batch = found(impatient.batch(BATCH, OLDER))
        if not found(batch.comparison).unread:
            break
        sleep(0.1)
    assert batch == patient
    assert found(batch.comparison).turns


def test_a_live_run_without_facts_yet_is_running(library: Library):
    folder = library.root / BATCH
    save_summary(folder, [result("xbow/a", Status.INCOMPLETE, attempt) for attempt in (1, 2)])
    with exclusive(batch_lock(folder), wait=True):
        batch = found(Library(library.root, patience=0).batch(BATCH, None))
    assert batch.runs[1].status == "waiting"
    assert batch.runs[0].status == "running"


def test_an_unreadable_timeline_is_not_read_again_and_again(library: Library, reads: list[Path]):
    folder = library.root / BATCH / "xbow/a/1"
    pack(folder / "events.jsonl")
    _ = packed(folder / "events.jsonl").write_bytes(b"not zstd")
    for _ in range(3):
        batch = found(library.batch(BATCH, None))
        assert found(batch.runs[0].facts).coverage == ("Timeline unreadable",)
    assert reads == [folder]


def test_a_live_attempt_saves_no_digest(library: Library):
    save_summary(library.root / BATCH, [result("xbow/a", Status.INCOMPLETE)])
    with exclusive(batch_lock(library.root / BATCH), wait=True):
        assert library.batch(BATCH, None)
        assert library.run(BATCH, "xbow/a", 1)
    assert not (library.root / BATCH / "xbow/a/1" / timelines.DIGEST).exists()


def test_unstable_reads_never_enter_the_cache(library: Library, monkeypatch: pytest.MonkeyPatch):
    snapshot = found(library.find(BATCH))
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
