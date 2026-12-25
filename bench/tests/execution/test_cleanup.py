import subprocess
from pathlib import Path

import pytest
from tasks import task

from bench import cli, manual, paths
from bench.docker import CLEANUP_SECONDS
from bench.execution import cleanup, images, names
from bench.execution.names import Names
from bench.locks import batch_lock, exclusive


def test_down_removes_only_the_images_the_task_built(monkeypatch: pytest.MonkeyPatch):
    commands: list[tuple[str, ...]] = []

    def command(args: list[str], **_kwargs: object):
        commands.append(tuple(args))
        built = (
            tuple(args[1:3]) == ("image", "ls") and ("docker", "image", "rm", "-f", "built") not in commands
        )
        return subprocess.CompletedProcess(args, 0, stdout="built\n" if built else "")

    monkeypatch.setattr(subprocess, "run", command)
    assert cleanup.down(names.Names(task("xbow", "XBEN-001-24").project)) == []
    label = "label=com.docker.compose.project=bench-xbow-xben-001-24"
    assert ("docker", "image", "ls", "-q", "--filter", label) in commands
    assert ("docker", "image", "rm", "-f", "built") in commands


@pytest.mark.parametrize("failure", ["ps", "image", "clean", "inspect", "rm"])
def test_inventory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str):
    sample = task("xbow", "sample", root=tmp_path)
    commands: list[list[str]] = []

    def command(args: list[str], timeout: float | None = None, **_kwargs: object):
        assert timeout
        assert 0 < timeout <= CLEANUP_SECONDS
        args = list(args)
        commands.append(args)
        if failure in ("inspect", "rm") and failure in args:
            raise subprocess.TimeoutExpired(args, timeout, "PRIVATE_OUT", "PRIVATE_ERR")
        failed = failure == "ps" and failure in args
        output = ""
        if failure in ("inspect", "rm") and args[1:3] == ["network", "ls"]:
            output = "owned"
        if failure == "image" and args[1:3] == ["image", "ls"]:
            output = "owned"
        return subprocess.CompletedProcess(args, int(failed), stdout=output, stderr="private")

    monkeypatch.setattr(subprocess, "run", command)
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: [sample])
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr("sys.argv", ["bench", "down", sample.id])
    if failure == "clean":
        cleanup.start_clean(names.Names(sample.project))
    else:
        with pytest.raises(RuntimeError) as caught:
            cleanup.start_clean(names.Names(sample.project))
        if failure in ("inspect", "rm"):
            assert "timed out" in str(caught.value)
            assert "PRIVATE_" not in str(caught.value)
    assert cli.main() == int(failure != "clean")
    if failure == "image":
        assert ["docker", "image", "rm", "-f", "owned"] in commands
    assert all("private" not in args for args in commands)


RUN = "bench-arithmetic-product-run-0123abcd"


SAMPLE = task("arithmetic", "product")


@pytest.fixture
def removed(monkeypatch: pytest.MonkeyPatch):
    """The projects and image tags that were removed, while Docker lists what one run and two batches left."""
    gone: list[str] = []

    def listing(*args: str, **_kwargs: object):
        return f"{RUN}-web-1\nunrelated\n" if args[0] == "ps" else ""

    def down(names: Names):
        gone.append(names.project)
        return list[str]()

    monkeypatch.setattr(cleanup, "docker", listing)
    monkeypatch.setattr(images, "docker", lambda *_args, **_kwargs: "latest\nlive\ndead\n")
    monkeypatch.setattr(images, "quiet", lambda *args: gone.append(args[-1]))
    monkeypatch.setattr(cleanup, "down", down)
    monkeypatch.setattr(manual, "down", down)
    return gone


def test_the_next_batch_removes_only_what_dead_ones_left(removed: list[str]):
    tags = [f"{image}:dead" for image in (images.PROXY_IMAGE, images.RECORDER_IMAGE)]
    with exclusive(batch_lock(Path("live")), wait=False):
        with exclusive(RUN, wait=False):
            cleanup.sweep()
        assert removed == tags
        removed.clear()
        assert manual.remove([SAMPLE])
    assert removed == [RUN, *tags, SAMPLE.project]
