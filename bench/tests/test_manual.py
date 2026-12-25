import os
import re
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from tasks import SETUP, task

from bench import cli, manual, paths
from bench.docker import CLEANUP_SECONDS
from bench.execution import images, model_proxy, names
from bench.suites.base import Challenge


def test_proxy_command(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """`bench proxy` starts the run's proxy on a network of the caller's and removes it on Ctrl-C."""
    commands: list[list[str]] = []
    variables = {
        "OPENAI_API_KEY": "openai-key",
        "OPENAI_BASE_URL": "https://example.test/v1",
        "DEEPINFRA_API_KEY": "deepinfra-key",
        "DEEPINFRA_BASE_URL": "https://example.test/v1/openai",
    }
    for key, value in variables.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("UNRELATED", "keep")

    def docker(args: list[str], env: dict[str, str] | None = None, **_kwargs: object):
        commands.append(list(args))
        env = dict(os.environ) if env is None else env
        assert env["UNRELATED"] == "keep"
        if args[1] == "create":
            assert variables.items() <= env.items()
            assert all(value not in arg for value in variables.values() for arg in args)
        else:
            assert variables.keys().isdisjoint(env)
        if args[1] == "build":
            return subprocess.CompletedProcess(args, 0, stdout="sha256:manual\n")
        if args[1] == "logs":
            raise KeyboardInterrupt
        return subprocess.CompletedProcess(args, 0, stdout="fixture-id", stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(sys, "argv", ["bench", "proxy", "--network", "scope", "--cents", "300"])
    before = signal.getsignal(signal.SIGINT)
    assert cli.main() == 0
    assert signal.getsignal(signal.SIGINT) == before
    output = capsys.readouterr()
    assert output.out == ""
    settings = output.err
    match = re.search(r"OPENAI_BASE_URL=http://model-proxy:8000/openai/v1 -e OPENAI_API_KEY=(\S+)", settings)
    assert (
        "-e DEEPINFRA_BASE_URL=http://model-proxy:8000/deepinfra/v1/openai -e DEEPINFRA_API_KEY=" in settings
    )
    assert match
    [create] = [command for command in commands if command[1] == "create"]
    [build] = [command for command in commands if command[1] == "build"]
    assert f"{images.PROXY_IMAGE}:latest" in build
    assert create[-1] == "sha256:manual"
    assert commands.index(build) < commands.index(create)
    assert f"PROXY_TOKEN={match[1]}" in create
    assert [arg for arg in create if arg in variables] == list(variables)
    assert "CENTS=300" in create
    assert "PROXY_PORT=8000" in create
    assert create[3] == "bench-proxy-scope"
    name = "fixture-id"
    assert ["docker", "network", "connect", "--alias", "model-proxy", "scope", name] in commands
    assert ["docker", "logs", "-f", name] in commands
    assert commands[-1] == ["docker", "rm", "-f", name]


@pytest.mark.parametrize("failure", ["interrupt", "timeout", "logs"])
def test_proxy_always_cleans_up(monkeypatch: pytest.MonkeyPatch, failure: str):
    commands: list[str] = []

    def docker(args: list[str], **_kwargs: object):
        commands.append(args[1])
        if args[1] == "start" and failure == "interrupt":
            raise KeyboardInterrupt
        failed = (args[1], failure) in {("exec", "timeout"), ("logs", "logs")}
        return subprocess.CompletedProcess(args, int(failed), stdout="fixture-id", stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(model_proxy, "PROXY_READY_SECONDS", 0 if failure == "timeout" else 1)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(sys, "argv", ["bench", "proxy", "--network", "scope"])
    if failure == "timeout":
        with pytest.raises(SystemExit, match="did not start"):
            _ = cli.main()
    else:
        assert cli.main() == (1 if failure == "logs" else 0)
    assert commands[-1] == "rm"


def test_manual_proxy_ownership(monkeypatch: pytest.MonkeyPatch):
    commands: list[list[str]] = []

    def command(args: list[str], **_kwargs: object):
        commands.append(list(args))
        if args[1] == "build":
            return subprocess.CompletedProcess(args, 0, stdout="sha256:manual")
        if args[1] == "create":
            return subprocess.CompletedProcess(args, 0, stdout=args[3] + "-id")
        if args[1] == "logs" and sum(c[1] == "logs" for c in commands) == 1:
            with pytest.raises(cli.BusyError):
                _ = manual.serve_proxy("first", 10, SETUP.models)
            assert manual.serve_proxy("other", 10, SETUP.models) == 0
        return subprocess.CompletedProcess(args, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", command)
    assert manual.serve_proxy("first", 10, SETUP.models) == 0
    assert [args[-1] for args in commands if args[1] == "rm"] == [
        "bench-proxy-other-id",
        "bench-proxy-first-id",
    ]


@pytest.mark.parametrize("stage", ["create", "existing", "remove", "cancel", "interrupt cleanup"])
def test_manual_proxy_cleanup(monkeypatch: pytest.MonkeyPatch, stage: str):
    removed: list[str] = []
    label = ""

    def command(args: list[str], timeout: float | None = None, **_kwargs: object):
        nonlocal label
        if args[1] == "build":
            assert timeout is None
            return subprocess.CompletedProcess(args, 0, stdout="sha256:manual")
        if args[1] == "create":
            label = args[args.index("--label") + 1]
            assert label.startswith("bench.proxy-owner=")
            if stage == "create":
                raise KeyboardInterrupt
            return subprocess.CompletedProcess(
                args, int(stage == "existing"), stdout="owned", stderr="PRIVATE"
            )
        if args[1] == "ps":
            assert args[2:] == ["-aq", "--no-trunc", "--filter", f"label={label}"]
            return subprocess.CompletedProcess(args, 0, stdout="" if stage == "existing" else "owned\n")
        if args[1] == "logs" and stage == "cancel":
            raise KeyboardInterrupt
        if args[1] == "rm":
            assert timeout
            assert 0 < timeout <= CLEANUP_SECONDS
            removed.extend(args[3:])
            if stage == "interrupt cleanup":
                raise KeyboardInterrupt
            return subprocess.CompletedProcess(args, int(stage != "create"), stderr="PRIVATE")
        return subprocess.CompletedProcess(args, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", command)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr("sys.argv", ["bench", "proxy", "--network", "scope"])
    if stage == "create":
        assert cli.main() == 0
    else:
        message = {"existing": "docker create failed", "interrupt cleanup": "cleanup interrupted"}
        with pytest.raises(SystemExit, match=message.get(stage, "docker rm failed")) as error:
            _ = cli.main()
        assert "PRIVATE" not in str(error.value)
    assert removed == ([] if stage == "existing" else ["owned"])


def test_manual_up_rolls_back_on_prompt_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sample = task("xbow", "sample", root=tmp_path)
    removed: list[names.Names] = []
    monkeypatch.setattr(paths, "RUNS", tmp_path)
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(paths, "SALT", tmp_path / ".salt")
    monkeypatch.setattr(manual, "start_clean", lambda *_args: None)
    monkeypatch.setattr(manual, "read_blueprint", lambda *_args: None)
    monkeypatch.setattr(manual, "up", lambda *_args: Challenge("edge"))
    monkeypatch.setattr(manual, "down", removed.append)
    with pytest.raises(FileNotFoundError):
        manual.start_by_hand(sample, tmp_path, "salt")
    assert removed == [names.Names(sample.project)]
