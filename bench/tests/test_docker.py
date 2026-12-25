from contextlib import nullcontext

import pytest

from bench import docker as docker_client
from bench.docker import DockerError


@pytest.mark.parametrize(
    ("version", "enough"), [("29.7.2", True), ("28.0.0-rc.1", True), ("27.5.1", False), ("", False)]
)
def test_an_old_docker_is_refused(monkeypatch: pytest.MonkeyPatch, version: str, enough: bool):
    monkeypatch.setattr(docker_client, "docker", lambda *_args: version + "\n")
    with nullcontext() if enough else pytest.raises(DockerError, match="28 or newer"):
        docker_client.check_engine()
