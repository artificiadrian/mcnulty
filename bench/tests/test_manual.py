import re
import signal
from pathlib import Path
from subprocess import TimeoutExpired
from types import SimpleNamespace

import pytest
from fake_docker import Container, FakeDocker, Problem
from mcnulty.providers.registry import PROVIDERS
from tasks import SETUP, installation, task

from bench import manual
from bench.cli import run_command
from bench.docker import CLEANUP_SECONDS
from bench.execution.images import PROXY_IMAGE
from bench.execution.model_proxy import ModelSource
from bench.locks import BusyError
from bench.records import frozen

NAME = "bench-proxy-scope"
SETTINGS = {
    "OPENAI_API_KEY": "openai-key",
    "OPENAI_BASE_URL": "https://example.test/v1",
    "DEEPINFRA_API_KEY": "deepinfra-key",
    "DEEPINFRA_BASE_URL": "https://example.test/v1/openai",
}


def test_proxy_command(tmp_path: Path, docker: FakeDocker, capsys: pytest.CaptureFixture[str]):
    """`bench proxy` starts the run's proxy on a network of the caller's and removes it on Ctrl-C."""
    docker.networks["scope"] = set()
    # The proxy needs a moment until it answers.
    docker.fail("exec scope", 1)
    docker.fail("logs scope", KeyboardInterrupt)
    here = installation(tmp_path, models=ModelSource(PROVIDERS, frozen(SETTINGS)))
    before = signal.getsignal(signal.SIGINT)
    assert run_command(["proxy", "--network", "scope", "--cents", "300"], here) == 0
    assert signal.getsignal(signal.SIGINT) == before
    out, err = capsys.readouterr()
    assert out == ""
    match = re.search(r"OPENAI_BASE_URL=http://model-proxy:8000/openai/v1 -e OPENAI_API_KEY=(\S+)", err)
    assert match
    assert "-e DEEPINFRA_BASE_URL=http://model-proxy:8000/deepinfra/v1/openai -e DEEPINFRA_API_KEY=" in err
    [proxy] = docker.created
    assert (proxy.name, proxy.image) == (NAME, f"sha256:{PROXY_IMAGE}:latest")
    assert {f"PROXY_TOKEN={match[1]}", "CENTS=300", "PROXY_PORT=8000"} <= set(proxy.options)
    # The keys go to this command alone, and never onto its command line.
    assert [arg for arg in proxy.options if arg in SETTINGS] == list(SETTINGS)
    assert {call.step: dict(call.env) for call in docker.calls if call.env} == {"create scope": SETTINGS}
    assert not [arg for call in docker.calls for arg in call.args if arg in SETTINGS.values()]
    [connect] = docker.called("network connect scope")
    assert "model-proxy" in connect.args
    assert [call.timeout for call in docker.called("build")] == [None]
    assert (docker.containers, docker.networks) == ({}, {"scope": set()})


@pytest.mark.parametrize(
    ("problems", "outcome"),
    [
        ({"create scope": KeyboardInterrupt}, 0),
        ({"start scope": KeyboardInterrupt}, 0),
        ({"exec scope": TimeoutExpired}, "did not start"),
        ({"logs scope": 1}, 1),
        ({"rm scope": 1}, "docker rm failed"),
        ({"logs scope": KeyboardInterrupt, "rm scope": 1}, "docker rm failed"),
        ({"rm scope": KeyboardInterrupt}, "cleanup interrupted"),
    ],
)
def test_proxy_always_cleans_up(
    tmp_path: Path, docker: FakeDocker, problems: dict[str, Problem], outcome: int | str
):
    docker.networks["scope"] = set()
    for step, problem in problems.items():
        docker.fail(step, problem)
    argv = ["proxy", "--network", "scope"]
    if isinstance(outcome, int):
        assert run_command(argv, installation(tmp_path)) == outcome
    else:
        with pytest.raises(SystemExit, match=outcome) as error:
            _ = run_command(argv, installation(tmp_path))
        assert "PRIVATE" not in str(error.value)
    [removal] = docker.called("rm scope")
    assert removal.timeout
    assert removal.timeout <= CLEANUP_SECONDS
    assert list(docker.containers) == ([NAME] if problems.get("rm scope") == 1 else [])


def test_another_container_with_the_proxys_name_stays(tmp_path: Path, docker: FakeDocker):
    docker.networks["scope"] = set()
    docker.containers[NAME] = Container(NAME)
    with pytest.raises(SystemExit, match="docker create failed"):
        _ = run_command(["proxy", "--network", "scope"], installation(tmp_path))
    assert list(docker.containers) == [NAME]


def test_a_network_has_one_proxy_at_a_time(docker: FakeDocker, monkeypatch: pytest.MonkeyPatch):
    docker.networks |= {"first": set(), "other": set()}
    running: list[list[str]] = []

    def serve(_command: list[str], **_kwargs: object):
        running.append(list(docker.containers))
        if len(running) == 1:
            with pytest.raises(BusyError):
                _ = manual.serve_proxy("first", 10, SETUP.models)
            assert manual.serve_proxy("other", 10, SETUP.models) == 0
            assert list(docker.containers) == ["bench-proxy-first"]
        return SimpleNamespace(returncode=0)

    # The fake returns at once, so this one acts while the first proxy still runs.
    monkeypatch.setattr(manual, "subprocess", SimpleNamespace(run=serve))
    assert manual.serve_proxy("first", 10, SETUP.models) == 0
    assert running == [["bench-proxy-first"], ["bench-proxy-first", "bench-proxy-other"]]
    assert not docker.containers


def test_a_task_started_by_hand(tmp_path: Path, docker: FakeDocker, capsys: pytest.CaptureFixture[str]):
    sample = task("xbow", "XBEN-a", root=tmp_path)
    docker.config = '{"services": {"web": {"ports": [{"target": 80}]}, "db": {}}}'
    with pytest.raises(FileNotFoundError):
        manual.start_by_hand(sample, tmp_path / "runs", "salt")
    assert (docker.containers, docker.networks) == ({}, {})

    sample.folder.mkdir(parents=True)
    _ = (sample.folder / "benchmark.json").write_text('{"description": "A shop."}', encoding="utf-8")
    manual.start_by_hand(sample, tmp_path / "runs", "salt")
    assert "targets: web:80\n" in capsys.readouterr().out
    assert "A shop." in (tmp_path / "runs/up/xbow/XBEN-a/prompt.md").read_text(encoding="utf-8")
    assert docker.networks == {f"{sample.project}-edge": {f"{sample.project}-web-1"}}
    assert manual.remove([sample])
    assert (docker.containers, docker.networks) == ({}, {})
