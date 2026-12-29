import logging
from compression import zstd
from pathlib import Path
from typing import Any

import pytest
from fake_docker import FakeDocker
from tasks import SETUP, task

from bench import batch
from bench.batch import run_batch
from bench.saved import archive
from bench.saved.archive import ArchiveError, locate, open_log, pack, pack_attempt, packed
from bench.saved.batches import Batch

DATA = b'{"kind":"asked"}\n' * 200_000


def attempt(folder: Path, **logs: bytes):
    folder.mkdir(parents=True)
    for name, data in logs.items():
        _ = (folder / f"{name}.jsonl").write_bytes(data)
    return folder


def names(folder: Path):
    return sorted(path.name for path in folder.iterdir())


def read(log: Path):
    with open_log(log) as file:
        return file.read()


@pytest.mark.parametrize("data", [DATA, b"no newline \xff"])
def test_a_packed_log_reads_back_the_same(tmp_path: Path, data: bytes):
    log = tmp_path / "model.jsonl"
    _ = log.write_bytes(data)
    assert read(log) == data
    pack(log)
    assert names(tmp_path) == ["model.jsonl.zst"]
    assert read(log) == data


def test_an_empty_log_stays(tmp_path: Path):
    folder = attempt(tmp_path / "run", model=b"")
    pack_attempt(folder)
    assert names(folder) == ["model.jsonl"]


def test_a_damaged_copy_keeps_the_original(tmp_path: Path):
    folder = attempt(tmp_path / "run", model=DATA)
    _ = packed(folder / "model.jsonl").write_bytes(b"")
    with pytest.raises(ArchiveError):
        pack_attempt(folder)
    _ = (folder / "model.final.jsonl").write_bytes(DATA)
    with pytest.raises(ArchiveError):
        pack_attempt(folder)
    assert (folder / "model.jsonl").read_bytes() == DATA
    assert (folder / "model.final.jsonl").read_bytes() == DATA


def test_a_bad_copy_keeps_the_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    log = tmp_path / "model.jsonl"
    _ = log.write_bytes(DATA)

    def cut(_source: object, stream: zstd.ZstdFile, _size: int):
        _ = stream.write(DATA[:-1])

    monkeypatch.setattr(archive.shutil, "copyfileobj", cut)
    with pytest.raises(ArchiveError):
        pack(log)
    assert names(tmp_path) == ["model.jsonl"]
    assert log.read_bytes() == DATA


def test_an_interrupted_pack_leaves_no_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    log = tmp_path / "model.jsonl"
    _ = log.write_bytes(DATA)

    def interrupt(*_args: object):
        raise KeyboardInterrupt

    monkeypatch.setattr(archive, "check_copy", interrupt)
    with pytest.raises(KeyboardInterrupt):
        pack(log)
    assert names(tmp_path) == ["model.jsonl"]


def test_a_second_original_never_replaces_the_packed_copy(tmp_path: Path):
    log = tmp_path / "model.jsonl"
    _ = log.write_bytes(DATA)
    pack(log)
    # A reader that stalled past the end of its run opens the log again.
    log.touch()
    assert locate(log) == packed(log)
    with pytest.raises(ArchiveError):
        pack(log)
    assert read(log) == DATA
    # Stopping between the two last steps of a pack leaves both files.
    _ = log.write_bytes(DATA)
    pack(log)
    assert names(tmp_path) == ["model.jsonl.zst"]


def test_a_link_is_not_packed(tmp_path: Path):
    target = tmp_path / "elsewhere"
    _ = target.write_bytes(DATA)
    folder = attempt(tmp_path / "run")
    (folder / "model.jsonl").symlink_to(target)
    pack_attempt(folder)
    assert names(folder) == ["model.jsonl"]
    assert target.read_bytes() == DATA


def test_only_an_identical_rejected_log_is_removed(tmp_path: Path):
    repeated = attempt(tmp_path / "repeated", model=DATA)
    _ = (repeated / "model.final.jsonl").write_bytes(DATA)
    pack_attempt(repeated)
    assert names(repeated) == ["model.jsonl.zst"]

    different = attempt(tmp_path / "different", model=DATA)
    _ = (different / "model.final.jsonl").write_bytes(DATA + b"{}\n")
    pack_attempt(different)
    assert names(different) == ["model.final.jsonl.zst", "model.jsonl.zst"]
    assert read(different / "model.final.jsonl") == DATA + b"{}\n"

    alone = attempt(tmp_path / "alone")
    _ = (alone / "model.final.jsonl").write_bytes(DATA)
    pack_attempt(alone)
    assert names(alone) == ["model.final.jsonl.zst"]


def test_a_failed_pack_keeps_the_batch_going(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, docker: FakeDocker
):
    def full(_log: Path):
        message = "No space left on device"
        raise OSError(message)

    run_task = batch.run_task

    def logged(*args: Any, run_dir: Path, **options: Any):
        result = run_task(*args, run_dir=run_dir, **options)
        _ = (run_dir / "model.jsonl").write_bytes(DATA)
        return result

    monkeypatch.setattr(batch, "run_task", logged)
    docker.output = {"workspace/report.md": "42"}
    plan = [task("arithmetic", "product")], Batch("fixture", (), 1, 5, 1), SETUP
    assert run_batch(attempt(tmp_path / "good"), *plan) == 0
    assert "model.jsonl.zst" in names(tmp_path / "good/arithmetic/product/1")
    monkeypatch.setattr(archive, "pack", full)
    with caplog.at_level(logging.WARNING):
        assert run_batch(attempt(tmp_path / "full"), *plan) == 0
    assert "logs stay uncompressed" in caplog.text
    assert "model.jsonl" in names(tmp_path / "full/arithmetic/product/1")
