import tempfile
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_locks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Keep simulated projects from contending with real projects and other test processes."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
