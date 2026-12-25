import logging
from pathlib import Path
from subprocess import TimeoutExpired

import pytest
from fake_docker import COMPOSE_PROJECT, Container, FakeDocker, Problem
from tasks import add_checkouts, installation, task

from bench import manual
from bench.cli import run_command
from bench.docker import CLEANUP_SECONDS
from bench.execution import cleanup, images, runner
from bench.execution.evidence import Failures
from bench.execution.names import Names
from bench.locks import batch_lock, exclusive, lock_path

RUN = "bench-arithmetic-product-run-0123abcd"
SAMPLE = task("arithmetic", "product")


def leave(docker: FakeDocker, project: str):
    """What a killed copy of a task leaves: Bench's own parts and those that Compose labelled."""
    names = Names(project)
    container, volume, image = f"{project}-web-1", f"{project}_data", f"{project}-web"
    docker.containers |= {name: Container(name) for name in (container, names.harness)}
    docker.networks |= {f"{project}_default": {container}, names.edge: {container, names.harness}}
    docker.volumes.add(volume)
    docker.images[image] = image
    parts = (container, f"{project}_default", volume, image)
    docker.labels |= dict.fromkeys(parts, f"{COMPOSE_PROJECT}={project}")


def left(docker: FakeDocker, project: str):
    parts = (*docker.containers, *docker.networks, *docker.volumes, *docker.images)
    return [part for part in parts if part.startswith(project)]


def test_down_removes_only_what_belongs_to_the_copy(docker: FakeDocker):
    other = "bench-xbow-xben-001-240"
    for project in ("bench-xbow-xben-001-24", other):
        leave(docker, project)
    kept = left(docker, other)
    # A container that somebody attached by hand is only disconnected.
    docker.containers["mine"] = Container("mine")
    docker.networks["bench-xbow-xben-001-24-edge"].add("mine")
    assert cleanup.down(Names("bench-xbow-xben-001-24")) == []
    assert left(docker, "bench-xbow-xben-001-24") == kept
    assert "mine" in docker.containers


@pytest.mark.parametrize(
    ("step", "problem", "message"),
    [
        ("ps", 1, "docker ps failed"),
        ("image rm", 1, "image bench-xbow-xben-a-web"),
        ("network inspect edge", TimeoutExpired, "timed out"),
        ("network rm edge", TimeoutExpired, "timed out"),
    ],
)
def test_failed_cleanup_is_reported(
    tmp_path: Path,
    docker: FakeDocker,
    capsys: pytest.CaptureFixture[str],
    step: str,
    problem: Problem,
    message: str,
):
    here = installation(tmp_path)
    add_checkouts(here, "xbow/XBEN-a")
    project = "bench-xbow-xben-a"
    argv = ["down", "xbow/XBEN-a"]
    for clean in (lambda: cleanup.start_clean(Names(project)), lambda: run_command(argv, here)):
        leave(docker, project)
        docker.fail(step, problem)
        try:
            assert clean() == 1
            text = capsys.readouterr().err
        except (RuntimeError, SystemExit) as error:
            text = str(error)
        assert message in text
        assert "PRIVATE_" not in text
    assert run_command(argv, here) == 0
    cleanup.start_clean(Names(project))
    assert not left(docker, project)
    assert all(call.timeout and call.timeout <= CLEANUP_SECONDS for call in docker.calls)


def test_the_next_batch_removes_only_what_dead_ones_left(
    docker: FakeDocker, caplog: pytest.LogCaptureFixture
):
    leave(docker, RUN)
    docker.containers["unrelated"] = Container("unrelated")
    for image in (images.PROXY_IMAGE, images.RECORDER_IMAGE):
        docker.images |= {f"{image}:{tag}": f"{image}-{tag}" for tag in ("latest", "live", "dead")}
    before = left(docker, "")
    dead = {f"{image}:dead" for image in (images.PROXY_IMAGE, images.RECORDER_IMAGE)}
    with exclusive(batch_lock(Path("live")), wait=False):
        with exclusive(RUN, wait=False):
            cleanup.sweep()
        assert left(docker, "") == [part for part in before if part not in dead]
        leave(docker, SAMPLE.project)
        docker.fail("network rm edge", 1)
        assert manual.remove([SAMPLE])
        assert left(docker, "bench-arithmetic") == [f"{RUN}-edge"]
        assert "a killed run left network" in caplog.text
        assert lock_path(RUN).exists()
        assert manual.remove([SAMPLE])
        assert not lock_path(RUN).exists()
    assert left(docker, "") == [part for part in before if part not in dead and not part.startswith(RUN)]


def test_a_ctrl_c_during_cleanup_does_not_stop_it(docker: FakeDocker, caplog: pytest.LogCaptureFixture):
    leave(docker, RUN)
    docker.fail("ps", KeyboardInterrupt)
    failures = Failures()
    with exclusive(RUN, wait=False), caplog.at_level(logging.WARNING):
        runner.clean_up(Names(RUN), failures)
    assert not left(docker, RUN)
    assert (failures.cancelled, failures.details) == (True, [])
