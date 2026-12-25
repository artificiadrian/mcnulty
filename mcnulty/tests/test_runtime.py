"""Run the built image the way an evaluation does: copy the task in, start it, copy /out back."""

import json
import os
import subprocess
from pathlib import Path
from time import monotonic, sleep
from typing import cast
from uuid import uuid4

import pytest

IMAGE = os.environ.get("MCNULTY_IMAGE", "mcnulty:local")
TESTS = Path(__file__).resolve().parent


def docker(*args: str):
    return subprocess.run(["docker", *args], check=True, text=True, capture_output=True).stdout


def responses(name: str):
    trace = subprocess.run(
        ["docker", "exec", name, "cat", "/out/trace.jsonl"], check=False, text=True, capture_output=True
    )
    return trace.stdout.count('"event": "response"')


PROBES = {
    "nmap": "nmap --version",
    "sqlmap": "sqlmap --version",
    "ffuf": "ffuf -V",
    "whatweb": "whatweb --version",
    "curl": "curl --version",
    "git": "git --version",
    "ip": "ip -V",
    "ss": "ss -V",
    "node": "node --version",
}
"""For each command the prompt names, a command line that exits zero when it runs."""

DECLARED_TOOLS_PRESENT = """
import json, sys
from pathlib import Path
from mcnulty.machine import COMMANDS, PACKAGES, WORDLISTS
from mcnulty.tool import Script
from mcnulty.worker import session
with session(Path('/tmp/toolcheck')) as run:
    probes = json.loads(sys.argv[1])
    assert tuple(probes) == COMMANDS
    for command, probe in probes.items():
        result = run(Script(code=f'r = sh({probe!r})\\nr.returncode, r.stdout[:40]', timeout=None))
        assert result.output.startswith('(0, '), (command, result.message)
    for package in PACKAGES:
        result = run(Script(code=f'import {package}', timeout=None))
        assert result.exit_code == 0, (package, result.message)
    # The Dockerfile names the lists. Each one it fetched must hold words.
    sizes = [path.stat().st_size for path in Path(WORDLISTS).glob('*.txt')]
    assert sizes and min(sizes) > 0, sizes
print('tools-ok')
"""


def test_declared_tools_run_in_the_image():
    """Every tool and package the prompt names works in the image through run, so the lists cannot drift."""
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--entrypoint",
            "/opt/mcnulty/.venv/bin/python",
            IMAGE,
            "-c",
            DECLARED_TOOLS_PRESENT,
            json.dumps(PROBES),
        ],
        check=False,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "tools-ok" in result.stdout


OWNERSHIP_ON_LINUX = """
from pathlib import Path
from time import sleep
from mcnulty import tool
from mcnulty.tool import Script
from mcnulty.worker import session
tool.CALL_SECONDS = 2
def alive(pid):
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
    except FileNotFoundError:
        return False
def zombies():
    states = [path.read_text().rsplit(')', 1)[1].split()[0] for path in Path('/proc').glob('[0-9]*/stat')]
    return states.count('Z')
with session(Path('/tmp/owner')) as run:
    for _ in range(50):
        run(Script(code="sh('sleep 0.01 &')", timeout=None))
    run(Script(code="import time; time.sleep(0.3)", timeout=None))
    run(Script(code="pass", timeout=None))
    assert zombies() == 0, zombies()
    # Orphans are reaped between calls too, so a call that never ends cannot fill the pid limit.
    run(Script(code="sh('for i in $(seq 50); do (sleep 0.01 &) ; done')", timeout=None))
    sleep(2.5)
    assert zombies() == 0, zombies()
    probe = "open('/proc/self/comm').read(), open('/proc/self/oom_score_adj').read()"
    name = run(Script(code=probe, timeout=None))
    assert name.output == "('mcnulty-kernel\\\\n', '1000\\\\n')\\n", name.output
    # A bg start script backgrounds a server and exits. The server outlives a later timeout.
    run(Script(code="bg('sleep 300 & echo $! > server')", timeout=None))
    run(Script(code="import time; time.sleep(0.5)", timeout=None))
    server = int(Path('/tmp/owner/server').read_text())
    assert 'stopped after 2 seconds' in run(Script(code="time.sleep(20)", timeout=None)).output
    assert alive(server)
assert not alive(server)
print('ownership-ok')
"""


def test_process_ownership_on_linux():
    """Linux adopts orphans under the interpreter: it reaps them and a timeout spares those of bg jobs."""
    result = subprocess.run(
        [
            "docker", "run", "--rm", "--network", "none", "--init", "--pids-limit", "1024",
            "--entrypoint", "/opt/mcnulty/.venv/bin/python", IMAGE, "-c", OWNERSHIP_ON_LINUX,
        ],
        check=False,
        text=True,
        capture_output=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ownership-ok" in result.stdout


@pytest.mark.parametrize(("task", "status"), [("calculate", 0), ("hang", 130), ("crash", 0)])
def test_runtime(tmp_path: Path, task: str, status: int):
    (tmp_path / "task").mkdir()
    _ = (tmp_path / "task/prompt.md").write_text(task, encoding="utf-8")
    name = f"mcnulty-test-{uuid4().hex[:12]}"
    _ = docker(
        "create", "--name", name, "--network", "none", "--init", "-e", "OPENAI_API_KEY=fixture",
        "-v", f"{TESTS}:/opt/mcnulty/tests:ro", "--entrypoint", "/opt/mcnulty/.venv/bin/python",
        IMAGE, "-m", "tests.offline",
    )  # fmt: skip
    try:
        _ = docker("cp", f"{tmp_path / 'task'}/.", f"{name}:/task")
        _ = docker("start", name)
        if status == 130:
            deadline = monotonic() + 60
            while responses(name) < 2:
                assert monotonic() < deadline
                sleep(0.2)
            _ = docker("stop", "--timeout", "10", name)
        assert int(docker("wait", name)) == status, docker("logs", name)
        _ = docker("cp", f"{name}:/out/.", str(tmp_path / "out"))
    finally:
        _ = subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True)
    out = tmp_path / "out"
    assert (out / "workspace/partial").read_text(encoding="utf-8") == "42"
    events = [json.loads(row) for row in (out / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[3]["exit_code"] == 0, events[3]["output"]
    if status == 130:
        assert events[-1]["reason"] == "cancelled"
    elif task == "crash":
        assert events[-1]["reason"] == "interpreter_lost"
    else:
        assert events[6]["output"] == "42\n"
        assert events[-1]["reason"] == "completed"
        assert (out / "workspace/report.md").read_text(encoding="utf-8") == "42"


CONTROLLER_IS_SEALED = """
import os, subprocess, sys
from mcnulty.cli import harden
harden()
environment = subprocess.run(['cat', f'/proc/{os.getpid()}/environ'], capture_output=True, check=False)
assert environment.returncode != 0, environment.stdout
assert sys.prefix == '/opt/mcnulty/.venv', sys.prefix
print('sealed-ok')
"""


def test_the_entrypoint_hides_the_controller():
    """The controller's command line names no python, and its memory is closed to model code."""
    listed = docker("image", "inspect", "--format", "{{json .Config.Entrypoint}}", IMAGE)
    entrypoint = cast("list[str]", json.loads(listed))
    assert not [part for part in entrypoint if "python" in part], entrypoint
    assert "usage:" in docker("run", "--rm", "--network", "none", IMAGE, "--help")
    result = subprocess.run(
        [
            "docker", "run", "--rm", "--network", "none", "--entrypoint", entrypoint[3], IMAGE,
            "-P", "-c", CONTROLLER_IS_SEALED,
        ],
        check=False,
        text=True,
        capture_output=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
    assert "sealed-ok" in result.stdout
