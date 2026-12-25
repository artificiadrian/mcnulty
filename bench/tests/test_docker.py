from contextlib import nullcontext
from pathlib import Path

import pytest
from fake_docker import FakeDocker

from bench.docker import DockerError, check_engine, run_docker


@pytest.mark.parametrize(
    ("version", "enough"), [("29.7.2", True), ("28.0.0-rc.1", True), ("27.5.1", False), ("", False)]
)
def test_an_old_docker_is_refused(docker: FakeDocker, version: str, enough: bool):
    docker.version = f"{version}\n"
    with nullcontext() if enough else pytest.raises(DockerError, match="28 or newer"):
        check_engine()


def test_commands_add_to_benchs_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    program = tmp_path / "docker"
    _ = program.write_text('#!/bin/sh\nprintf "$1 $OWN $ADDED \\377"', encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin")
    monkeypatch.setenv("OWN", "own")
    result = run_docker("logs", env={"ADDED": "added"}, timeout=5)
    # Logs can hold any bytes.
    assert (result.returncode, result.stdout) == (0, "logs own added \N{REPLACEMENT CHARACTER}")
