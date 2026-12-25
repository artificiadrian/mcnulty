import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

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


LAUNCH = """
import os, sys
from dataclasses import replace
from pathlib import Path
from bench import cli, paths
folder = Path(sys.argv[1])
paths.LOCKS = folder / "locks"
here = replace(cli.read_installation(os.environ), runs=folder / "runs", checkouts=folder / "empty")
sys.exit(cli.run_command(sys.argv[2:], here))
"""


def bench(folder: Path, fake: str, *arguments: str, **variables: str):
    """Run the real command with `fake` in place of Docker. Its own process group stands in for the
    terminal's foreground group, which Ctrl-C reaches."""
    path = folder / "bin/docker"
    path.parent.mkdir()
    _ = path.write_text(f"#!{sys.executable}\n{fake}", encoding="utf-8")
    path.chmod(0o755)
    env = os.environ | {
        "PATH": f"{path.parent}:{os.environ['PATH']}",
        "FAKE_STATE": str(folder),
        "OPENAI_API_KEY": "fixture",
        **variables,
    }
    command = [sys.executable, "-c", LAUNCH, str(folder), *arguments]
    completed = subprocess.run(
        command, timeout=30, check=False, text=True, capture_output=True, env=env, start_new_session=True
    )
    [batch] = (folder / "runs").iterdir()
    return completed, batch


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGKILL])
def test_interrupted_batch(tmp_path: Path, sig: signal.Signals):
    arguments = ["run", "arithmetic", "--repeat", "2", "--image", "fixture"]
    completed, batch = bench(tmp_path, FAKE_DOCKER, *arguments, FAKE_SIGNAL=str(sig.value))
    killed = sig == signal.SIGKILL
    assert completed.returncode == (-sig if killed else 130), completed.stderr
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
    completed, batch = bench(tmp_path, REPEATED_CTRL_C, "run", "arithmetic/product", "--image", "fixture")
    assert completed.returncode == 130, completed.stderr
    [result] = json.loads((batch / "summary.json").read_text(encoding="utf-8"))
    assert result["status"] == "cancelled", result["reason"]
    done = (tmp_path / "done").read_text(encoding="utf-8").splitlines()
    assert "stop --timeout" in done
    assert "network rm" in done
