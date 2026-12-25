from subprocess import TimeoutExpired

import pytest
from fake_docker import Container, FakeDocker, Problem

from bench.execution import servers


@pytest.mark.parametrize("problem", [TimeoutExpired, 1], ids=["probe hangs", "server never answers"])
def test_readiness_limits_each_probe(monkeypatch: pytest.MonkeyPatch, docker: FakeDocker, problem: Problem):
    times = iter((0, 1, 2, 3, servers.READY_SECONDS))
    monkeypatch.setattr(servers, "monotonic", lambda: next(times))
    docker.containers["owned"] = Container("owned")
    docker.networks["scope"] = set()
    docker.fail("exec owned", problem)
    with pytest.raises(RuntimeError, match="did not start"):
        servers.start_server("owned", "scope", "some-host", 23456)
    assert docker.steps == ["network connect owned", "start owned", "exec owned"]
    assert "some-host" in docker.calls[0].args
    limits = [servers.READY_SECONDS - elapsed for elapsed in (1, 2, 3)]
    assert [call.timeout for call in docker.calls] == limits
