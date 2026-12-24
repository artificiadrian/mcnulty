import logging
from compression import zstd
from pathlib import Path

import pytest
from mcnulty.providers.registry import PROVIDERS

from bench import archive, paths
from bench.archive import ArchiveError, locate, open_log, pack, pack_attempt, packed
from bench.batch import pack_batch
from bench.cli import pack_batches
from bench.locks import batch_lock, exclusive

DATA = b'{"kind":"asked"}\n' * 200_000


def attempt(folder: Path, **logs: bytes):
    folder.mkdir(parents=True)
    for name, data in logs.items():
        (folder / f"{name}.jsonl").write_bytes(data)
    return folder


def names(folder: Path):
    return sorted(path.name for path in folder.iterdir())


def read(log: Path):
    with open_log(log) as file:
        return file.read()


@pytest.mark.parametrize("data", [DATA, b"no newline \xff"])
def test_a_packed_log_reads_back_the_same(tmp_path: Path, data: bytes):
    log = tmp_path / "events.jsonl"
    log.write_bytes(data)
    assert read(log) == data
    pack(log)
    assert names(tmp_path) == ["events.jsonl.zst"]
    assert read(log) == data


def test_an_empty_log_stays(tmp_path: Path):
    batch = tmp_path / "batch"
    folder = attempt(batch / "suite/a/1", events=b"", model=b"")
    pack_attempt(folder)
    assert pack_batch(batch) == (0, 0, [])
    assert names(folder) == ["events.jsonl", "model.jsonl"]


def test_a_damaged_copy_keeps_the_original(tmp_path: Path):
    folder = attempt(tmp_path / "run", model=DATA)
    packed(folder / "model.jsonl").write_bytes(b"")
    with pytest.raises(ArchiveError):
        pack_attempt(folder)
    (folder / "model.final.jsonl").write_bytes(DATA)
    with pytest.raises(ArchiveError):
        pack_attempt(folder)
    assert (folder / "model.jsonl").read_bytes() == DATA
    assert (folder / "model.final.jsonl").read_bytes() == DATA


def test_a_bad_copy_keeps_the_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    log = tmp_path / "events.jsonl"
    log.write_bytes(DATA)

    def cut(source: object, stream: zstd.ZstdFile, _size: int):
        stream.write(DATA[:-1])

    monkeypatch.setattr(archive.shutil, "copyfileobj", cut)
    with pytest.raises(ArchiveError):
        pack(log)
    assert names(tmp_path) == ["events.jsonl"]
    assert log.read_bytes() == DATA


def test_an_interrupted_pack_leaves_no_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    log = tmp_path / "events.jsonl"
    log.write_bytes(DATA)

    def interrupt(*_args: object):
        raise KeyboardInterrupt

    monkeypatch.setattr(archive, "check_copy", interrupt)
    with pytest.raises(KeyboardInterrupt):
        pack(log)
    assert names(tmp_path) == ["events.jsonl"]


def test_a_second_original_never_replaces_the_packed_copy(tmp_path: Path):
    log = tmp_path / "model.jsonl"
    log.write_bytes(DATA)
    pack(log)
    # A reader that stalled past the end of its run opens the log again.
    log.touch()
    assert locate(log) == packed(log)
    with pytest.raises(ArchiveError):
        pack(log)
    assert read(log) == DATA
    # Stopping between the two last steps of a pack leaves both files.
    log.write_bytes(DATA)
    pack(log)
    assert names(tmp_path) == ["model.jsonl.zst"]


def test_a_link_is_not_packed(tmp_path: Path):
    target = tmp_path / "elsewhere"
    target.write_bytes(DATA)
    folder = attempt(tmp_path / "run")
    (folder / "events.jsonl").symlink_to(target)
    pack_attempt(folder)
    assert names(folder) == ["events.jsonl"]
    assert target.read_bytes() == DATA


def test_only_an_identical_rejected_log_is_removed(tmp_path: Path):
    repeated = attempt(tmp_path / "repeated", model=DATA)
    (repeated / "model.final.jsonl").write_bytes(DATA)
    pack_attempt(repeated)
    assert names(repeated) == ["model.jsonl.zst"]

    different = attempt(tmp_path / "different", model=DATA)
    (different / "model.final.jsonl").write_bytes(DATA + b"{}\n")
    pack_attempt(different)
    assert names(different) == ["model.final.jsonl.zst", "model.jsonl.zst"]
    assert read(different / "model.final.jsonl") == DATA + b"{}\n"

    alone = attempt(tmp_path / "alone")
    (alone / "model.final.jsonl").write_bytes(DATA)
    pack_attempt(alone)
    assert names(alone) == ["model.final.jsonl.zst"]


def test_packing_a_batch(tmp_path: Path):
    batch = tmp_path / "batch"
    first = attempt(batch / "suite/a/1", events=DATA, model=DATA)
    replaced = attempt(batch / "replaced/suite/a/1/1", events=DATA)
    written = attempt(first / "out", events=DATA)
    before, after, problems = pack_batch(batch)
    assert before == 3 * len(DATA)
    assert 0 < after < before / 100
    assert not problems
    assert "events.jsonl.zst" in names(first)
    assert names(replaced) == ["events.jsonl.zst"]
    # The harness wrote this file, so it is evidence and not a log.
    assert names(written) == ["events.jsonl"]
    assert pack_batch(batch) == (0, 0, [])


def test_a_running_batch_is_skipped(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    batch = tmp_path / "batch"
    folder = attempt(batch / "suite/a/1", events=DATA)
    with exclusive(batch_lock(batch), wait=False):
        assert pack_batches([batch]) == 1
    assert "still running" in capsys.readouterr().err
    assert names(folder) == ["events.jsonl"]


def test_pack_covers_every_batch_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    from bench.cli import main

    monkeypatch.setattr(paths, "RUNS", tmp_path / "runs")
    folders = [attempt(tmp_path / "runs" / name / "suite/a/1", events=DATA) for name in ("one", "two")]
    monkeypatch.setattr("sys.argv", ["bench", "pack"])
    assert main() == 0
    assert "Freed 6.8 MB" in capsys.readouterr().out
    assert [names(folder) for folder in folders] == [["events.jsonl.zst"]] * 2


def test_a_failed_pack_keeps_the_batch_going(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    from bench import batch as batches
    from bench.execution.resources import Images
    from bench.results import Batch, incomplete
    from bench.suites.base import Status, Task

    def finished(suite: object, _root: Path, task: Task, *, run_dir: Path, attempt: int, **_rest: object):
        run_dir.mkdir(parents=True)
        (run_dir / "events.jsonl").write_bytes(DATA)
        row = incomplete(task, attempt, batches.SUITES["arithmetic"], image="image")
        return row.model_copy(update={"status": Status.PASS})

    def full(_log: Path):
        message = "No space left on device"
        raise OSError(message)

    monkeypatch.setattr(batches, "run_task", finished)
    images = Images(harness="image", recorder="recorder", proxy="proxy")
    plan = [Task("arithmetic", "product")], Batch("fixture", (), 1, 5, 1), images
    assert batches.run_batch(attempt(tmp_path / "good"), *plan, PROVIDERS) == 0
    assert names(tmp_path / "good/arithmetic/product/1") == ["events.jsonl.zst"]
    monkeypatch.setattr(archive, "pack", full)
    with caplog.at_level(logging.WARNING):
        assert batches.run_batch(attempt(tmp_path / "full"), *plan, PROVIDERS) == 0
    assert "logs stay uncompressed" in caplog.text
    assert names(tmp_path / "full/arithmetic/product/1") == ["events.jsonl"]
