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


def run_in_image(
    script: str, *args: str, python: str = "/opt/mcnulty/.venv/bin/python", options: tuple[str, ...] = ()
):
    """Runs `script` with the controller's Python, which fails when an assertion in it does. `options` are
    for `docker run`."""
    result = subprocess.run(
        [
            "docker", "run", "--rm", "--network", "none", "--init", "--pids-limit", "1024",
            *options, "--entrypoint", python, IMAGE, "-P", "-c", script, *args,
        ],
        check=False,
        text=True,
        capture_output=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr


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
    "strings": "strings --version",
    "file": "file --version",
    "nc": "nc -h",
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
"""


def test_declared_tools_run_in_the_image():
    """Every tool and package the prompt names works in the image through run, so the lists cannot drift."""
    run_in_image(DECLARED_TOOLS_PRESENT, json.dumps(PROBES))


INSTALLED_PACKAGE_IMPORTS = """
from pathlib import Path
from zipfile import ZipFile
from mcnulty.tool import Script
from mcnulty.worker import session
wheel = Path('/tmp/sample-1.0-py3-none-any.whl')
with ZipFile(wheel, 'w') as files:
    files.writestr('sample.py', 'answer = 42')
    facts = {
        'METADATA': 'Metadata-Version: 2.1\\nName: sample\\nVersion: 1.0\\n',
        'WHEEL': 'Wheel-Version: 1.0\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n',
        'RECORD': '',
    }
    for name, text in facts.items():
        files.writestr(f'sample-1.0.dist-info/{name}', text)
with session(Path('/tmp/installs')) as run:
    result = run(Script(code=f'sh("pip install --no-index {wheel}", check=True)', timeout=None))
    assert result.exit_code == 0, result.message
    result = run(Script(code='import sample; sample.answer', timeout=None))
    assert result.output.strip() == '42', result.message
"""


def test_the_interpreter_imports_what_the_model_installs():
    """The prompt names `pip install`, and it must reach the interpreter that is already running."""
    run_in_image(INSTALLED_PACKAGE_IMPORTS)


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
"""


def test_process_ownership_on_linux():
    """Linux adopts orphans under the interpreter: it reaps them and a timeout spares those of bg jobs."""
    run_in_image(OWNERSHIP_ON_LINUX)


LOSS_ON_LINUX = """
import os, socket
from pathlib import Path
from mcnulty.tool import Script
from mcnulty.worker import Cause, session
def call(run, code):
    return run(Script(code=code, timeout=60))
def others():
    return sorted({int(path.name) for path in Path('/proc').glob('[0-9]*')} - {1, os.getpid()})
ORPHANS = r'''
sh('setsid python3 -m http.server 8123 >/dev/null 2>&1 & setsid sleep 301 &')
job = bg('setsid sleep 302 & sleep 303')
while sh('curl -s 127.0.0.1:8123').returncode: pass
'''
EAT = "print('before', flush=True); import time; time.sleep(0.5); x = bytearray(2 ** 30)"
with session(Path('/tmp/loss')) as run:
    started = call(run, ORPHANS)
    assert started.exit_code == 0, started.message
    lost = call(run, 'os = __import__("os"); os._exit(5)')
    assert lost.loss.cause is Cause.EXIT, lost
    # Beside init and this process, only the new interpreter is left, not even a zombie. The port is free.
    assert len(others()) == 1, others()
    socket.create_server(('127.0.0.1', 8123)).close()
    # When only a child ran out of memory, the interpreter's own end is not blamed on that.
    code = f'import os, subprocess, sys; print(subprocess.run([sys.executable, "-c", {EAT!r}]).returncode)'
    child = call(run, code + '; os._exit(6)')
    assert child.output.startswith('before'), child
    assert child.loss.cause is Cause.EXIT, child
    full = call(run, EAT)
    assert full.loss.cause is Cause.MEMORY, full
    assert full.output.startswith('before'), full
    assert call(run, '6 * 7').message == '[call 5]\\n42\\n'
assert not others(), others()
"""


def test_a_lost_interpreter_on_linux():
    """It leaves no process or port behind, not even orphans in a session of their own, and a call that runs
    out of memory is named as such. The container has a small limit, so the machine keeps its memory."""
    run_in_image(LOSS_ON_LINUX, options=("--memory", "256m", "--memory-swap", "256m"))


@pytest.mark.parametrize(
    ("task", "status"), [("calculate", 0), ("compact", 0), ("hang", 130), ("crash", 0), ("crashes", 0)]
)
def test_runtime(tmp_path: Path, task: str, status: int):
    (tmp_path / "task").mkdir()
    _ = (tmp_path / "task/instructions.md").write_text(task, encoding="utf-8")
    name = f"mcnulty-test-{uuid4().hex[:12]}"
    _ = docker(
        "create", "--name", name, "--network", "none", "--init", "-e", "OPENAI_API_KEY=fixture",
        "-v", f"{TESTS}:/opt/mcnulty/tests:ro", "--entrypoint", "/opt/mcnulty/.venv/bin/python",
        # Fewer tokens than one simulated turn, so every run long enough is shortened.
        IMAGE, "-m", "tests.offline", "--compact-at", "100",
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
    rows = (out / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events: list[dict[str, object]] = [json.loads(row) for row in rows]
    assert events[3]["exit_code"] == 0, events[3]["output"]
    if status == 130:
        assert events[-1]["reason"] == "cancelled"
    elif task == "crashes":
        assert events[-1]["reason"] == "interpreter_lost"
    else:
        outputs = [str(event["output"]) for event in events if event["event"] == "tool_result"]
        shortened = ["42 False True\n", "call 1 code: value = 6 * 7\n"]
        assert outputs[-2:] == shortened if task == "compact" else outputs[-1] == "42\n"
        assert "Your context was shortened." in str(events) or task != "compact"
        assert events[-1]["reason"] == "completed"
        assert (out / "workspace/report.md").read_text(encoding="utf-8") == "42"


CONTROLLER_IS_SEALED = """
import os, subprocess, sys
from mcnulty.cli import harden
harden()
environment = subprocess.run(['cat', f'/proc/{os.getpid()}/environ'], capture_output=True, check=False)
assert environment.returncode != 0, environment.stdout
assert sys.prefix == '/opt/mcnulty/.venv', sys.prefix
"""


def test_the_entrypoint_hides_the_controller():
    """The controller's command line names no python, and its memory is closed to model code."""
    listed = docker("image", "inspect", "--format", "{{json .Config.Entrypoint}}", IMAGE)
    entrypoint = cast("list[str]", json.loads(listed))
    assert not [part for part in entrypoint if "python" in part], entrypoint
    assert "usage:" in docker("run", "--rm", "--network", "none", IMAGE, "--help")
    run_in_image(CONTROLLER_IS_SEALED, python=entrypoint[3])
