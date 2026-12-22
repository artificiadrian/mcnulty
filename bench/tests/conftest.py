import io
import os
import tarfile
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

type WriteOutput = Callable[[object, Mapping[str, str]], None]


@pytest.fixture(autouse=True)
def isolated_locks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Keep simulated projects from contending with real projects and other test processes."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


def write_output(stdout: object, files: Mapping[str, str]):
    """Stream `files` under out/workspace/ as `docker cp NAME:/out -` does, to the descriptor a fake docker
    receives as its stdout."""
    assert isinstance(stdout, int)
    with os.fdopen(os.dup(stdout), "wb") as stream, tarfile.open(fileobj=stream, mode="w|") as archive:
        for folder in ("out", "out/workspace"):
            entry = tarfile.TarInfo(folder)
            entry.type = tarfile.DIRTYPE
            entry.mode = 0o755
            archive.addfile(entry)
        for name, text in files.items():
            data = text.encode()
            entry = tarfile.TarInfo(f"out/{name}")
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))


@pytest.fixture(name="write_output")
def write_output_fixture() -> WriteOutput:
    return write_output
