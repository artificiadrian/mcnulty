import errno
import io
import os
import tarfile
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from bench.capture.model_events import ModelStream
from bench.capture.timeline import Timeline
from bench.docker import DockerError
from bench.execution import evidence


def archive(*entries: tuple[tarfile.TarInfo, bytes]):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as written:
        for entry, data in entries:
            entry.size = len(data)
            written.addfile(entry, io.BytesIO(data))
    _ = buffer.seek(0)
    return buffer


def entry(name: str, kind: bytes = tarfile.REGTYPE, link: str = ""):
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = link
    return info


def test_output_skips_what_a_model_can_plant_outside_files(tmp_path: Path):
    """Device nodes, FIFOs and links out of the folder are skipped; the rest is copied."""
    stream = archive(
        (entry("out/workspace/report.md"), b"42"),
        (entry("out/null", tarfile.CHRTYPE), b""),
        (entry("out/pipe", tarfile.FIFOTYPE), b""),
        (entry("out/escape", tarfile.SYMTYPE, "/etc/passwd"), b""),
        (entry("out/up", tarfile.SYMTYPE, "../../outside"), b""),
        (entry("out/inside", tarfile.SYMTYPE, "workspace/report.md"), b""),
    )
    assert evidence.extract_output(stream, tmp_path) == evidence.Extracted(complete=True, unwritable=0)
    out = tmp_path / "out"
    assert (out / "workspace/report.md").read_text(encoding="utf-8") == "42"
    assert (out / "inside").read_text(encoding="utf-8") == "42"
    assert sorted(path.name for path in out.iterdir()) == ["inside", "workspace"]


def test_one_odd_file_leaves_the_report_readable(tmp_path: Path):
    """A link to a skipped file, and a file where a folder has to be and a link where a folder is."""
    stream = archive(
        (entry("out/null", tarfile.CHRTYPE), b""),
        (entry("out/linked", tarfile.LNKTYPE, "out/null"), b""),
        (entry("out/www"), b"a file"),
        (entry("out/www/index.html"), b"not in a folder"),
        (entry("out/folder", tarfile.DIRTYPE), b""),
        (entry("out/folder", tarfile.LNKTYPE, "out/www"), b""),
        (entry("out/workspace/report.md"), b"42"),
    )
    assert evidence.extract_output(stream, tmp_path) == evidence.Extracted(complete=True, unwritable=2)
    assert (tmp_path / "out/workspace/report.md").read_bytes() == b"42"


def test_a_full_disk_is_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def full(*_args: object, **_kwargs: object):
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(tarfile.TarFile, "extract", full)
    with pytest.raises(OSError, match="full"):
        _ = evidence.extract_output(archive((entry("out/a"), b"1")), tmp_path)


def test_output_stops_at_its_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Each file counts its declared size, so a sparse file cannot fill the host."""
    monkeypatch.setattr(evidence, "OUTPUT_BYTES", 10)
    stream = archive(
        (entry("out/first"), b"12345"), (entry("out/large"), b"x" * 20), (entry("out/last"), b"1")
    )
    assert not evidence.extract_output(stream, tmp_path).complete
    assert (tmp_path / "out/first").read_bytes() == b"12345"
    assert not (tmp_path / "out/large").exists()
    assert not (tmp_path / "out/last").exists()


def test_large_files_do_not_crowd_out_the_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(evidence, "OUTPUT_BYTES", 10)

    def cp(*args: str, stdout: int, **_kwargs: object):
        everything = args[1] == "harness:/out"
        files = [(entry("out/workspace/calls"), b"x" * 20)] if everything else [(entry("report.md"), b"42")]
        _ = os.write(stdout, archive(*files).getvalue())
        return CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(evidence, "run_docker", cp)
    evidence.copy_output("harness", tmp_path, ModelStream(Timeline(tmp_path / "events.jsonl"), ""))
    assert (tmp_path / "out/workspace/report.md").read_bytes() == b"42"
    assert "the rest was not copied" in (tmp_path / "events.jsonl").read_text(encoding="utf-8")


def test_output_that_is_no_archive_is_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def silent(*args: str, **_kwargs: object):
        return CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(evidence, "run_docker", silent)
    model = ModelStream(Timeline(tmp_path / "events.jsonl"), "")
    with pytest.raises(DockerError, match="could not be extracted"):
        evidence.copy_output("harness", tmp_path, model)
