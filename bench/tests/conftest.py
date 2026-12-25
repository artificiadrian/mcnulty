import io
import os
import tarfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import nullcontext
from pathlib import Path

import pytest
from litestar import Litestar
from litestar.testing import TestClient
from timelines import BATCH, EVENTS, OLDER, finished, result

from bench import batch as batches
from bench import paths
from bench.dashboard import api as dashboard
from bench.dashboard.library import Library
from bench.execution.images import Images
from bench.results import save_summary
from bench.suites.base import Status

type WriteOutput = Callable[[object, Mapping[str, str]], None]


@pytest.fixture(autouse=True)
def isolated_locks(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Keep simulated projects from contending with real projects and other test processes. A test that uses
    Docker needs the real locks, or it would take the containers of a running batch for leftovers."""
    if request.node.get_closest_marker("docker") is None:
        monkeypatch.setattr(paths, "LOCKS", tmp_path / "locks")


@pytest.fixture(autouse=True)
def no_private_tasks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Keep this machine's private suite out of the tests."""
    monkeypatch.setattr(paths, "PRIVATE", tmp_path / "private.json")


@pytest.fixture
def no_docker(monkeypatch: pytest.MonkeyPatch):
    """Let `run` and `continue_batch` work without Docker. The test replaces `run_task` itself."""

    def images(harness: str, _batch: str):
        return nullcontext(Images(harness=harness, recorder="r", proxy="p"))

    monkeypatch.setattr(batches, "check_engine", lambda: None)
    monkeypatch.setattr(batches, "sweep", lambda: None)
    monkeypatch.setattr(batches, "batch_images", images)
    monkeypatch.setattr(batches, "release_harness", lambda _batch: None)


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


@pytest.fixture
def library(tmp_path: Path):
    for name, status in ((OLDER, Status.FAIL), (BATCH, Status.PASS)):
        run_dir = tmp_path / name / "xbow/a/1"
        run_dir.mkdir(parents=True)
        lines = [*(item.model_dump_json() for item in [*EVENTS, finished(status)]), ""]
        _ = (run_dir / "events.jsonl").write_text("\n".join(lines), encoding="utf-8")
        save_summary(tmp_path / name, [result("xbow/a", status, usd=1), result("xbow/b", Status.INCOMPLETE)])
    return Library(tmp_path)


@pytest.fixture
def client(
    library: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient[Litestar]]:
    page = tmp_path / "page"
    (page / "_app").mkdir(parents=True)
    _ = (page / "_app" / "version.json").write_text("{}", encoding="utf-8")
    _ = (page / "200.html").write_text("<title>Bench</title>", encoding="utf-8")
    monkeypatch.setattr(dashboard, "PAGE", page)
    with TestClient(dashboard.make_app(library.root), base_url="http://bench.localhost") as client:
        yield client
