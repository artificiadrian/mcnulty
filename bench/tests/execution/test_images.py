import subprocess
import sys
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest
from saved import facts
from tasks import SETUP, task

from bench import cli, paths
from bench.batch import run_batch
from bench.docker import DockerError
from bench.execution import images, runner
from bench.results import Batch
from bench.suites.base import Status


def test_empty_build_id_stops_before_creation(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(images, "docker", lambda *_args, **_kwargs: "\n")
    with pytest.raises(DockerError, match="no image ID"):
        _ = images.build_proxy()


@pytest.mark.parametrize("failure", ["empty", "missing", "timeout"])
def test_failed_harness_lookup_precedes_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str):
    def docker(args: list[str], timeout: float, **_kwargs: object):
        if args[1] == "version":
            return subprocess.CompletedProcess(args, 0, stdout="29.0.0\n")
        if "ls" in args or args[1] == "ps":
            return subprocess.CompletedProcess(args, 0, stdout="")
        assert args[1:3] == ["image", "inspect"], "nothing may be created"
        assert args[-1] == "fixture"
        assert 0 < timeout <= 30
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, timeout, "PRIVATE_OUT", "PRIVATE_ERR")
        return subprocess.CompletedProcess(args, int(failure == "missing"), stdout="\n", stderr="PRIVATE_ERR")

    monkeypatch.setattr(paths, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path / "empty")
    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(sys, "argv", ["bench", "run", "arithmetic/product", "--image", "fixture"])
    with pytest.raises(SystemExit, match="has no image fixture") as error:
        _ = cli.main()
    assert "PRIVATE_" not in str(error.value)
    assert not paths.RUNS.exists()


PRODUCT = task("arithmetic", "product")
BATCH = Batch("fixture", (), 1, 1, 1)


@pytest.mark.parametrize("removed", [False, True])
def test_build_ids_survive_tag_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, removed: bool):
    tags = {
        BATCH.image: "sha256:harness",
        f"{images.PROXY_IMAGE}:first": "sha256:proxy",
        f"{images.RECORDER_IMAGE}:first": "sha256:recorder",
    }
    lookups: list[str] = []
    launched: list[str] = []

    def docker(args: list[str], **_kwargs: object):
        if args[1:3] == ["image", "inspect"]:
            lookups.append(args[-1])
            return subprocess.CompletedProcess(args, 0, stdout=tags[args[-1]] + " 1\n")
        if args[1] == "build":
            return subprocess.CompletedProcess(args, 0, stdout=tags[args[4]] + "\n")
        if args[1] == "create":
            launched.append(args[-1])
            if args[3].endswith("-harness"):
                assert "--pull=never" in args
                if removed and launched.count("sha256:harness") == 2:
                    return subprocess.CompletedProcess(args, 1, stderr="missing")
        if args[1] == "wait":
            return subprocess.CompletedProcess(args, 0, stdout="0")
        return subprocess.CompletedProcess(args, 0, stdout="")

    def follow(_source: str, command: list[str], *_args: object):
        if command[1] == "run":
            launched.append(command[command.index("-l") - 1])
        return nullcontext()

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(runner, "follow", follow)
    with images.batch_images(BATCH.image, "first") as built:
        tags[BATCH.image] = "sha256:other"
        _ = run_batch(
            tmp_path,
            [task("arithmetic", "product")],
            Batch(BATCH.image, (), 1, 5, 2),
            replace(SETUP, images=built),
        )
    first, second = map(facts, cli.snapshot(tmp_path).rows)
    assert first.image == second.image == "sha256:harness"
    assert first.exit_code == 0
    if removed:
        assert second.status == Status.ERROR
        assert "docker create failed" in second.reason
    else:
        assert second.exit_code == 0
    expected = ["sha256:proxy", "sha256:harness", "sha256:recorder"] * 2
    assert launched == (expected[:-1] if removed else expected)
    assert lookups == [BATCH.image]
