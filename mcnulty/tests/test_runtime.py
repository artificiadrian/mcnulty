"""Run the image from this checkout the way an evaluation does: copy the task in, start it, copy /out back."""

import json
import subprocess
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import pytest

TESTS = Path(__file__).resolve().parent


def docker(*args: str):
    return subprocess.run(["docker", *args], check=True, text=True, capture_output=True).stdout


def responses(name: str):
    trace = subprocess.run(
        ["docker", "exec", name, "cat", "/out/trace.jsonl"], check=False, text=True, capture_output=True
    )
    return trace.stdout.count('"event": "response"')


@pytest.fixture(scope="module")
def image():
    # A mutable local tag may belong to another checkout.
    return docker("build", "-q", "-f", str(TESTS.parent / "Dockerfile"), str(TESTS.parent.parent)).strip()


@pytest.mark.parametrize(("task", "status"), [("calculate", 0), ("hang", 130), ("crash", 0)])
def test_runtime(tmp_path: Path, task: str, status: int, image: str):
    (tmp_path / "task").mkdir()
    _ = (tmp_path / "task/prompt.md").write_text(task, encoding="utf-8")
    name = f"mcnulty-test-{uuid4().hex[:12]}"
    _ = docker(
        "create", "--name", name, "--network", "none", "--init", "-e", "OPENAI_API_KEY=fixture",
        "-v", f"{TESTS}:/opt/mcnulty/tests:ro", "--entrypoint", "/opt/mcnulty/.venv/bin/python",
        image, "-m", "tests.offline",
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
        assert int(docker("wait", name)) == status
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
        assert (out / "answer.txt").read_text(encoding="utf-8") == "42"
