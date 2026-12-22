import io
import tarfile
from pathlib import Path

import pytest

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
    assert evidence.extract_output(stream, tmp_path)
    out = tmp_path / "out"
    assert (out / "workspace/report.md").read_text(encoding="utf-8") == "42"
    assert (out / "inside").read_text(encoding="utf-8") == "42"
    assert sorted(path.name for path in out.iterdir()) == ["inside", "workspace"]


def test_output_stops_at_its_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Each file counts its declared size, so a sparse file cannot fill the host."""
    monkeypatch.setattr(evidence, "OUTPUT_BYTES", 10)
    stream = archive(
        (entry("out/first"), b"12345"), (entry("out/large"), b"x" * 20), (entry("out/last"), b"1")
    )
    assert not evidence.extract_output(stream, tmp_path)
    assert (tmp_path / "out/first").read_bytes() == b"12345"
    assert not (tmp_path / "out/large").exists()
    assert not (tmp_path / "out/last").exists()
