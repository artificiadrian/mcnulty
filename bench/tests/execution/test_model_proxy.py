import subprocess

import pytest

from bench.execution import model_proxy


def test_readiness_limits_each_probe(monkeypatch: pytest.MonkeyPatch):
    times = iter((0, 1, 2, 3))
    monkeypatch.setattr(model_proxy, "monotonic", lambda: next(times))
    deadlines: list[float] = []

    def command(args: list[str], timeout: float | None = None, **_kwargs: object):
        assert timeout
        deadlines.append(timeout)
        if args[1] == "exec":
            raise subprocess.TimeoutExpired(args, timeout)
        assert args[1:] in (
            ["start", "owned"],
            ["network", "connect", "--alias", "model-proxy", "scope", "owned"],
        )
        return subprocess.CompletedProcess(args, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", command)
    with pytest.raises(RuntimeError, match="did not start"):
        model_proxy.start_proxy("owned", "scope", 23456)
    assert deadlines == [model_proxy.PROXY_READY_SECONDS - elapsed for elapsed in (1, 2, 3)]
