import subprocess
from contextlib import nullcontext
from pathlib import Path

import pytest

from bench import cli, runner
from bench.report import Library
from bench.suite import Task


@pytest.mark.parametrize("stage", ["proxy", "harness", "build", "timeout"])
def test_private_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, stage: str
):
    task = Task("xbow", "sample") if stage == "build" else Task("arithmetic", "product")
    monkeypatch.setattr(cli, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(cli, "SALT_PATH", tmp_path / ".salt")
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    monkeypatch.setattr(runner.secrets, "token_urlsafe", lambda _: "PRIVATE_TOKEN")
    monkeypatch.setattr(runner, "flag_for", lambda *_args: "PRIVATE_FLAG")

    def command(args: list[str], **_kwargs: object):
        if "config" in args:
            return subprocess.CompletedProcess(args, 0, stdout='{"services": {}}')
        if args[1] == "create" and stage == "timeout":
            error = subprocess.TimeoutExpired(args, 5, "PRIVATE_OUT", "PRIVATE_ERR")
            raise error from OSError("PRIVATE_NEST")
        if "build" in args or (args[1] == "create" and args[3].endswith(stage)):
            return subprocess.CompletedProcess(args, 2, stdout="PRIVATE_OUT", stderr="PRIVATE_ERR")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", command)
    folder = tmp_path / "20261218-121212-000000"
    folder.mkdir()
    assert cli.run_batch(folder, [task], runner.Harness("fixture", (), 1), 5, 1) == 1
    api = Library(tmp_path).run(folder.name, task.id, 1)
    assert api
    operation = "build" if stage == "build" else "create"
    attempt = folder / task.id / "1"
    for text in (
        caplog.text,
        (attempt / "events.jsonl").read_text(encoding="utf-8"),
        (attempt / "result.json").read_text(encoding="utf-8"),
        (folder / "summary.json").read_text(encoding="utf-8"),
        api.model_dump_json(),
    ):
        assert "PRIVATE_" not in text
        assert operation in text
