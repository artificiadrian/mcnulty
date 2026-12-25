from dataclasses import replace
from pathlib import Path
from subprocess import TimeoutExpired

import pytest
from fake_docker import FakeDocker
from saved import facts
from tasks import SETUP, installation, task

from bench.batch import run_batch
from bench.cli import run_command
from bench.docker import DockerError
from bench.execution import images
from bench.saved.batches import Batch, snapshot
from bench.verdicts import Status


@pytest.mark.parametrize("removed", [False, True])
def test_build_ids_survive_tag_changes(tmp_path: Path, docker: FakeDocker, removed: bool):
    if removed:
        docker.fail("create harness", 0, 1)
    with images.batch_images("fixture", "first") as built:
        docker.images["fixture"] = "sha256:other"
        batch = Batch("fixture", (), 1, 5, 2)
        _ = run_batch(tmp_path, [task("arithmetic", "product")], batch, replace(SETUP, images=built))
    first, second = map(facts, snapshot(tmp_path).rows)
    assert first.image == second.image == "harness-id"
    assert first.exit_code == 0
    if removed:
        assert second.status == Status.ERROR
        assert "docker create failed" in second.reason
    else:
        assert second.exit_code == 0
    harness = "harness-id"
    parts = [f"sha256:{images.PROXY_IMAGE}:first", f"sha256:{images.GATEWAY_IMAGE}:first", harness]
    assert [part.image for part in docker.created] == (parts * 2)[: 6 - removed]
    assert all("--pull=never" in part.options for part in docker.created if part.image == harness)
    recorders = [command for command in docker.followed if "run" in command]
    assert len(recorders) == 2 - removed
    assert all(f"sha256:{images.RECORDER_IMAGE}:first" in command for command in recorders)
    assert docker.steps.count("image inspect") == 1


@pytest.mark.parametrize("failure", ["empty", "missing", "timeout"])
def test_failed_harness_lookup_precedes_setup(tmp_path: Path, docker: FakeDocker, failure: str):
    if failure == "timeout":
        docker.fail("image inspect", TimeoutExpired)
    elif failure == "empty":
        docker.images["fixture"] = ""
    else:
        del docker.images["fixture"]
    before = dict(docker.images)
    here = installation(tmp_path)
    with pytest.raises(SystemExit, match="has no image fixture") as error:
        _ = run_command(["run", "arithmetic/product", "--image", "fixture"], here)
    assert "PRIVATE_" not in str(error.value)
    assert docker.steps[-1] == "image inspect"
    assert (docker.images, docker.created, docker.networks) == (before, [], {})
    assert not here.runs.exists()


def test_empty_build_id_stops_before_creation(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(images, "docker", lambda *_args, **_kwargs: "\n")
    with pytest.raises(DockerError, match="no image ID"):
        _ = images.build_proxy()
