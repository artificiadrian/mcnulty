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


@pytest.mark.parametrize("stage", ["wait", "exit", "transfer", "cleanup", "multiple"])
def test_failed_finalization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str):
    task = Task("arithmetic", "product")
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    seen: list[str] = []

    def command(args: list[str], **_kwargs: object):
        action = args[1]
        failed = False
        if stage == "cleanup" and "wait" in seen and action == "ps":
            raise KeyboardInterrupt
        seen.append(action)
        if action == "wait" and stage == "wait":
            raise KeyboardInterrupt
        if action == "cp" and args[2].endswith(":/out/."):
            seen.append("output")
            if stage == "transfer":
                raise KeyboardInterrupt
            failed = stage == "multiple"
        if action in ("stop", "logs") and stage != "cleanup":
            failed = True
        value = "130" if stage == "exit" else "0"
        return subprocess.CompletedProcess(args, int(failed), stdout=value if action == "wait" else "")

    monkeypatch.setattr(subprocess, "run", command)
    repeat = 1 if stage == "multiple" else 2
    code = cli.run_batch(tmp_path, [task], runner.Harness("fixture", (), 1), 5, repeat)
    assert code == (1 if stage == "multiple" else 130)
    assert seen.count("wait") == 1
    assert seen.count("logs") == 2
    assert "output" in seen
    first = cli.load_summary(tmp_path)[0]
    assert first.grade is None
    if stage == "multiple":
        assert "docker cp" in first.detail
        assert "harness.final.log" in first.detail
        assert "model.final.jsonl" in first.detail
    if stage == "wait":
        assert "docker stop" in first.detail


@pytest.mark.parametrize("failure", ["ps", "status", "image", "dirty", "clean"])
def test_inventory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str):
    task = Task("xbow", "sample")
    suite = cli.SUITES[task.suite]
    commands: list[list[str]] = []

    def command(args: list[str], **_kwargs: object):
        args = list(args)
        commands.append(args)
        failed = failure in ("ps", "status") and failure in args
        output = ""
        if failure == "image" and args[1:3] == ["image", "ls"]:
            output = "owned"
        if failure == "dirty" and "status" in args:
            output = " M file"
        return subprocess.CompletedProcess(args, int(failed), stdout=output, stderr="private")

    monkeypatch.setattr(subprocess, "run", command)
    monkeypatch.setattr(cli, "all_tasks", lambda: [task])
    monkeypatch.setattr(cli, "CHECKOUTS", tmp_path)
    monkeypatch.setattr("sys.argv", ["bench", "down", task.id])
    if failure == "clean":
        runner.start_clean(suite, tmp_path, task)
    else:
        with pytest.raises(RuntimeError):
            runner.start_clean(suite, tmp_path, task)
    assert cli.main() == int(failure != "clean")
    if failure == "image":
        assert ["docker", "image", "rm", "-f", "owned"] in commands
    assert all("private" not in args for args in commands)


def test_cleanup_failure_keeps_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    finished = False

    def command(args: list[str], **_kwargs: object):
        nonlocal finished
        if args[1] == "wait":
            finished = True
        if args[1] == "cp" and args[2].endswith(":/out/."):
            out = Path(args[3])
            out.mkdir()
            (out / "answer.txt").write_text("42", encoding="utf-8")
        failed = finished and args[1] == "ps"
        return subprocess.CompletedProcess(args, int(failed), stdout="0" if args[1] == "wait" else "")

    monkeypatch.setattr(subprocess, "run", command)
    task = Task("arithmetic", "product")
    assert cli.run_batch(tmp_path, [task], runner.Harness("fixture", (), 1), 5, 1) == 0
    [saved] = cli.load_summary(tmp_path)
    assert "product matches" in saved.detail
    assert "docker ps failed" in saved.detail


def test_salt_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / ".salt"
    barrier = Barrier(2, timeout=5)
    generate = runner.secrets.token_hex

    def together(size: int):
        barrier.wait()
        return generate(size)

    monkeypatch.setattr(runner.secrets, "token_hex", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(runner.read_salt, [path, path])
    assert first == second == runner.read_salt(path)
    assert len(first) == 32
    assert path.stat().st_mode & 0o077 == 0


def test_invalid_or_interrupted_salt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / ".salt"

    def interrupt(*_args: object):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner.secrets, "token_hex", interrupt)
    with pytest.raises(KeyboardInterrupt):
        runner.read_salt(path)
    assert not path.exists()
    for invalid in ("", "abc", "g" * 32):
        path.write_text(invalid, encoding="utf-8")
        with pytest.raises(ValueError, match="salt"):
            runner.read_salt(path)
        assert path.read_text(encoding="utf-8") == invalid
