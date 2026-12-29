import sqlite3
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path

import pytest
from fake_docker import FakeDocker
from litestar import Litestar
from litestar.testing import TestClient
from timelines import BATCH, EVENTS, OLDER, finished, record, result

from bench import batch as batches
from bench import docker as docker_client
from bench import manual, paths
from bench.capture import layout, timeline
from bench.dashboard import api as dashboard
from bench.dashboard.library import Library
from bench.execution import evidence, runner
from bench.execution.images import Images
from bench.saved.batches import save_summary
from bench.verdicts import Status

PATIENCE = 60
"""Long enough for every timeline of a test, so that a busy machine changes no answer."""


@pytest.fixture(autouse=True)
def isolated_locks(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Keep simulated projects from contending with real projects and other test processes. A test that uses
    Docker needs the real locks, or it would take the containers of a running batch for leftovers."""
    if request.node.get_closest_marker("docker") is None:
        monkeypatch.setattr(paths, "LOCKS", tmp_path / "locks")


@pytest.fixture(autouse=True)
def closed_timelines(monkeypatch: pytest.MonkeyPatch):
    """Close what a test wrote and left unfinished, as the runner does."""
    opened: list[sqlite3.Connection] = []

    def create(path: Path):
        opened.append(layout.create(path))
        return opened[-1]

    monkeypatch.setattr(timeline, "create", create)
    yield
    for connection in opened:
        connection.close()


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch):
    """Answers every Docker command of Bench. A failure that a test asked for must have come."""
    fake = FakeDocker()
    for module in (docker_client, evidence):
        monkeypatch.setattr(module, "run_docker", fake.run_docker)
    monkeypatch.setattr(runner, "follow", fake.follow)
    monkeypatch.setattr(manual, "subprocess", fake)
    yield fake
    assert not any(fake.problems.values()), fake.problems


@pytest.fixture
def no_docker(monkeypatch: pytest.MonkeyPatch):
    """Let `run` and `continue_batch` work without Docker. The test replaces `run_task` itself."""

    def images(harness: str, _batch: str):
        return nullcontext(Images(harness=harness, recorder="r", proxy="p", gateway="g"))

    monkeypatch.setattr(batches, "check_engine", lambda: None)
    monkeypatch.setattr(batches, "sweep", lambda: None)
    monkeypatch.setattr(batches, "batch_images", images)
    monkeypatch.setattr(batches, "release_harness", lambda _batch: None)


@pytest.fixture
def library(tmp_path: Path):
    for name, status in ((OLDER, Status.FAIL), (BATCH, Status.PASS)):
        run_dir = tmp_path / name / "xbow/a/1"
        _ = record(run_dir, [*EVENTS, finished(status)])
        save_summary(tmp_path / name, [result("xbow/a", status, usd=1), result("xbow/b", Status.INCOMPLETE)])
    return Library(tmp_path, patience=PATIENCE)


@pytest.fixture
def client(
    library: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient[Litestar]]:
    page = tmp_path / "page"
    (page / "_app").mkdir(parents=True)
    _ = (page / "_app" / "version.json").write_text("{}", encoding="utf-8")
    _ = (page / "200.html").write_text("<title>Bench</title>", encoding="utf-8")
    monkeypatch.setattr(dashboard, "PAGE", page)
    with TestClient(
        dashboard.make_app(library.root, patience=PATIENCE), base_url="http://bench.localhost"
    ) as client:
        yield client
