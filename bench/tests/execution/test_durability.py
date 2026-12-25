import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

import pytest
from conftest import WriteOutput
from saved import facts
from tasks import SETUP, task

from bench.execution import compose, runner
from bench.results import Batch
from bench.suites.base import Challenge, Endpoint, Status

TASK = task("arithmetic", "product")
CHALLENGE = Challenge("edge", ("compose",), endpoints=(Endpoint("fixture", 80),))
STOPPED = json.dumps(
    {
        "Action": "die",
        "Actor": {"Attributes": {"com.docker.compose.service": "fixture", "exitCode": "137"}},
        "timeNano": 1_800_000_000_000_000_000,
    }
)


def test_incident_keeps_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_output: WriteOutput):
    def docker(args: list[str], **kwargs: object):
        if args[1] == "cp" and args[2].endswith(":/out"):
            write_output(kwargs["stdout"], {"workspace/report.md": "42", "stop_reason.txt": "error\n"})
        stdout = "0\n" if args[1] == "wait" else ""
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(compose, "create_edge", lambda _task: CHALLENGE)

    def follow(
        _source: str,
        command: list[str],
        handle: Callable[[str], None],
        _timeline: object,
        _copy: Path | None = None,
    ):
        if command[1] == "events":
            handle(STOPPED)
            handle(STOPPED.replace('"die"', '"oom"'))
        return nullcontext()

    monkeypatch.setattr(runner, "follow", follow)
    done = runner.run_task(
        TASK,
        SETUP,
        batch=Batch("fixture", (), 1, 3, 1),
        run_dir=tmp_path / "run",
    )
    result = facts(done)
    assert result.stop_reason == "error"
    assert result.grade == Status.PASS
    assert result.status == Status.PASS
    assert "fixture stopped with exit code 137" in done.evidence.summary
    assert "ran out of memory" not in done.evidence.summary


@pytest.mark.parametrize("data", [b"", b"future", b"\xff", b"completed\nprivate", b"error" + b"\n" * 100])
def test_invalid_stop_report(tmp_path: Path, data: bytes):
    _ = (tmp_path / "stop_reason.txt").write_bytes(data)
    assert runner.reported_stop(tmp_path) is None


def test_stop_report_ignores_links(tmp_path: Path):
    outside = tmp_path / "other"
    outside.mkdir()
    name = "stop_reason.txt"
    _ = (outside / name).write_text("refusal", encoding="utf-8")
    (tmp_path / name).symlink_to(outside / name)
    assert runner.reported_stop(tmp_path) is None
    (tmp_path / "out").symlink_to(outside)
    assert runner.reported_stop(tmp_path / "out") is None


# Stands in for the docker command. The second run signals Bench, once the first result is durable.
FAKE_DOCKER = """
import io, os, sys, tarfile, time
from pathlib import Path
state = Path(os.environ["FAKE_STATE"])
command, args = sys.argv[1], sys.argv[2:]
if command == "version":
    print("29.0.0")
if command == "build":
    print("sha256:build")
if command == "image" and args[-1] == "fixture":
    print("sha256:second 1" if (state / "ran").exists() else "sha256:first 1")
if command == "wait" and (state / "ran").exists():
    os.kill(os.getppid(), int(os.environ["FAKE_SIGNAL"]))
    time.sleep(5)
if command == "wait":
    (state / "ran").touch()
    print(0)
if command == "stop" and args[-1].endswith("-harness"):
    (state / "stopped").write_text("yes")
if command == "cp" and args[0].endswith(":/out"):
    files = {"out/workspace/report.md": b"42"}
    if (state / "stopped").exists():
        files["out/partial"] = b"saved"
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
"""


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGKILL])
def test_interrupted_batch(tmp_path: Path, sig: signal.Signals):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    _ = fake.write_text(f"#!{sys.executable}\n{FAKE_DOCKER}", encoding="utf-8")
    fake.chmod(0o755)
    runs = tmp_path / "runs"
    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_STATE": str(tmp_path),
        "FAKE_SIGNAL": str(sig.value),
        "OPENAI_API_KEY": "fixture",
    }
    script = """
import sys
from pathlib import Path
from bench import cli, paths
paths.RUNS = Path(sys.argv.pop(1))
paths.CHECKOUTS = paths.RUNS.parent / "empty"
paths.LOCKS = paths.RUNS.parent / "locks"
sys.exit(cli.main())
"""
    arguments = ["run", "arithmetic", "--repeat", "2", "--image", "fixture"]
    command = [sys.executable, "-c", script, str(runs), *arguments]
    completed = subprocess.run(command, timeout=20, check=False, text=True, capture_output=True, env=env)
    killed = sig == signal.SIGKILL
    assert completed.returncode == (-sig if killed else 130), completed.stderr
    [batch] = runs.iterdir()
    first, second = json.loads((batch / "summary.json").read_text(encoding="utf-8"))
    assert first["status"] == "pass"
    assert first["image"] == "sha256:first"
    assert second["status"] == ("incomplete" if killed else "cancelled")
    for result in (first, second):
        path = batch / result["task"] / str(result["attempt"]) / "result.json"
        assert result == json.loads(path.read_text(encoding="utf-8"))
    assert second["image"] == first["image"]
    if not killed:
        assert (batch / second["task"] / "2/out/partial").read_text(encoding="utf-8") == "saved"


# Stands in for the docker command. Once the run is cancelled, every command presses Ctrl-C again
# before it does its work, as a terminal sends it to the whole foreground process group.
REPEATED_CTRL_C = """
import os, signal, sys, time
from pathlib import Path
state = Path(os.environ["FAKE_STATE"])
if sys.argv[1:3] == ["image", "inspect"]:
    print("sha256:fixture 1")
if sys.argv[1] == "version":
    print("29.0.0")
if sys.argv[1] == "build":
    print("sha256:build")
if (state / "cancelled").exists():
    if sys.argv[1:3] == ["network", "ls"] and not (state / "removed").exists():
        print("sample")
    if sys.argv[1:3] == ["network", "rm"]:
        (state / "removed").touch()
    os.killpg(os.getppid(), signal.SIGINT)
    time.sleep(0.1)
    with (state / "done").open("a") as file:
        file.write(" ".join(sys.argv[1:3]) + "\\n")
elif sys.argv[1] == "wait":
    (state / "cancelled").touch()
    os.killpg(os.getppid(), signal.SIGINT)
    time.sleep(5)
"""


def test_repeated_ctrl_c_keeps_cleanup(tmp_path: Path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    _ = fake.write_text(f"#!{sys.executable}\n{REPEATED_CTRL_C}", encoding="utf-8")
    fake.chmod(0o755)
    runs = tmp_path / "runs"
    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_STATE": str(tmp_path),
        "OPENAI_API_KEY": "fixture",
    }
    script = """
import sys
from pathlib import Path
from bench import cli, paths
paths.RUNS = Path(sys.argv.pop(1))
paths.CHECKOUTS = paths.RUNS.parent / "empty"
paths.LOCKS = paths.RUNS.parent / "locks"
sys.exit(cli.main())
"""
    command = [sys.executable, "-c", script, str(runs), "run", "arithmetic/product", "--image", "fixture"]
    # Its own process group stands in for the terminal's foreground group, which Ctrl-C reaches.
    completed = subprocess.run(
        command, timeout=30, check=False, text=True, capture_output=True, env=env, start_new_session=True
    )
    assert completed.returncode == 130, completed.stderr
    [batch] = runs.iterdir()
    [result] = json.loads((batch / "summary.json").read_text(encoding="utf-8"))
    assert result["status"] == "cancelled", result["reason"]
    done = (tmp_path / "done").read_text(encoding="utf-8").splitlines()
    assert "stop --timeout" in done
    assert "network rm" in done
