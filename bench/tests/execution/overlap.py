"""Run with pytest -q tests/execution/overlap.py to check in Docker that runs of one task can overlap. It
calls no model."""

import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from time import monotonic, sleep
from typing import final

import pytest
from mcnulty.providers.registry import PROVIDERS

from bench.batch import run_batch
from bench.checkouts import fetch
from bench.execution.resources import ModelSource, Setup, build_images
from bench.frozen import frozen
from bench.locks import batch_lock, exclusive
from bench.results import Batch
from bench.suites.base import Pin
from bench.suites.grading import Flag
from bench.suites.prompts import manifest_prompt
from bench.suites.suite import Checkout, Services, Suite, Task

HARNESS = "bench-overlap-harness"
PROJECT = "bench-overlap-task"
FILES = {
    "tasks/task/benchmark.json": '{"description": "A made-up task."}',
    "tasks/task/init.txt": "read only",
    "tasks/task/logs/.gitkeep": "",
    "tasks/task/Dockerfile": (
        'FROM busybox\nARG FLAG\nRUN mkdir /www && echo "$FLAG" > /www/index.html\nUSER 1000\n'
        'CMD ["sh", "-c", "hostname > /evidence/$(hostname) && exec httpd -f -p 8080 -h /www"]\n'
    ),
    "tasks/task/docker-compose.yml": """\
services:
  web:
    build: .
    container_name: overlap_fixed_name
    ports: ["8080:8080"]
    volumes: ["./logs:/evidence", "./init.txt:/init.txt"]
  reader:
    image: busybox
    command: sleep 600
    init: true
    volumes: ["./logs:/seen"]
""",
}
AGENT = """\
import pathlib, signal, sys, time, urllib.request
signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
while not pathlib.Path("/go").exists():
    time.sleep(0.1)
pages = {urllib.request.urlopen(f"http://{host}:8080", timeout=10).read().decode().strip()
         for host in ("web", "overlap_fixed_name")}
[flag] = pages
folder = pathlib.Path("/out/workspace")
folder.mkdir(parents=True)
_ = (folder / "report.md").write_text(flag)
"""


def docker(*args: str):
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout.strip()


def git(root: Path, *args: str):
    identity = ("-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false")
    command = ["git", "-C", str(root), *identity, *args]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


def build_harness(root: Path, version: str):
    folder = root / "harness"
    folder.mkdir(exist_ok=True)
    _ = (folder / "agent.py").write_text(AGENT)
    lines = (
        "FROM python:3.15-slim",
        f"LABEL version={version}",
        "RUN mkdir -p /task /out",
        "COPY agent.py /",
    )
    _ = (folder / "Dockerfile").write_text("\n".join([*lines, 'CMD ["python", "/agent.py"]', ""]))
    _ = docker("build", "-q", "-t", HARNESS, str(folder))


def overlap_task(root: Path, commit: str):
    suite = Suite(
        name="overlap",
        source=Checkout(Pin(str(root / "origin"), commit)),
        services=Services("tasks/{task}/docker-compose.yml"),
        grading=Flag(),
        prompt=manifest_prompt,
    )
    return Task(suite, root / "checkout", "task")


def wait_until(check: Callable[[], bool]):
    deadline = monotonic() + 60
    while not check():
        assert monotonic() < deadline
        sleep(0.2)


def named(*args: str):
    return {name for name in docker(*args).split() if name.startswith(PROJECT)}


def containers():
    return named("ps", "-a", "--format", "{{.Names}}")


def run_of(container: str):
    return container.removesuffix("-harness")


@final
class Runner:
    """One `bench run` in a process of its own, waiting in its harness."""

    def __init__(self, root: Path, name: str, commit: str):
        before = harnesses()
        self.folder = root / "runs" / name
        command = [sys.executable, __file__, str(root), name, commit]
        self.process = subprocess.Popen(command, stdout=subprocess.DEVNULL, start_new_session=True)
        wait_until(lambda: bool(harnesses() - before) or self.process.poll() is not None)
        [self.harness] = harnesses() - before
        self.project = run_of(self.harness)

    def finish(self):
        _ = docker("exec", self.harness, "touch", "/go")
        code = self.process.wait(timeout=60)
        return code, json.loads((self.folder / "overlap/task/1/result.json").read_text())


def harnesses():
    return {name for name in named("ps", "--format", "{{.Names}}") if name.endswith("-harness")}


@pytest.fixture
def commit(tmp_path: Path):
    origin = tmp_path / "origin"
    for name, text in FILES.items():
        (origin / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (origin / name).write_text(text)
    _ = git(tmp_path, "init", "-q", str(origin))
    _ = git(origin, "add", ".")
    _ = git(origin, "commit", "-qm", "first")
    commit = git(origin, "rev-parse", "HEAD")
    build_harness(tmp_path, "first")
    yield commit
    # Only a failed check leaves anything to remove here.
    _ = subprocess.run(["pkill", "-KILL", "-f", f"{__file__} {tmp_path}"], check=False)
    if left := containers():
        _ = docker("rm", "-f", "-v", *left)
    for kind in ("network", "volume"):
        if left := named(kind, "ls", "--format", "{{.Name}}"):
            _ = docker(kind, "rm", *left)
    images = docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}}").split()
    own = {"first", "second", "third", "killed", "last"}
    left = [name for name in images if name.startswith(PROJECT) or name.rpartition(":")[2] in own]
    _ = docker("image", "rm", HARNESS, *left)


def test_runs_of_one_task_overlap(tmp_path: Path, commit: str):
    task = overlap_task(tmp_path, commit)
    fetch(Pin(str(tmp_path / "origin"), commit), task.root)
    first, second, cancelled = (Runner(tmp_path, name, commit) for name in ("first", "second", "third"))
    for runner in (first, second):
        seen = docker("exec", f"{runner.project}-reader-1", "ls", "/seen").split()
        assert len(seen) == 1, "services share the folder, runs do not"
    # The batches' images must survive this.
    build_harness(tmp_path, "second")

    cancelled.process.send_signal(signal.SIGINT)
    assert cancelled.process.wait(timeout=60) == 130
    code, result = first.finish()
    assert (code, result["status"], result["submitted"]) == (0, "pass", True), result
    assert not {name for name in containers() if name.startswith((first.project, cancelled.project))}

    killed = Runner(tmp_path, "killed", commit)
    os.killpg(killed.process.pid, signal.SIGKILL)
    _ = killed.process.wait()
    assert killed.harness in harnesses()
    last = Runner(tmp_path, "last", commit)
    assert harnesses() == {second.harness, last.harness}
    for runner in (second, last):
        code, result = runner.finish()
        assert (code, result["status"]) == (0, "pass"), result

    assert not containers()
    assert not named("network", "ls", "--format", "{{.Name}}")
    assert not named("volume", "ls", "--format", "{{.Name}}")
    assert not named("image", "ls", "--format", "{{.Repository}}")
    batches = {"first", "second", "third", "killed", "last"}
    images = docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}}").split()
    # The cancelled and the killed batch can still continue, so they keep their harness.
    assert {image for image in images if image.rpartition(":")[2] in batches} == {
        "bench-harness:third",
        "bench-harness:killed",
    }
    _ = docker("image", "rm", "bench-harness:third", "bench-harness:killed")
    assert git(task.root, "status", "--porcelain", "--ignored") == ""


if __name__ == "__main__":
    here, batch, pinned = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    chosen = overlap_task(here, pinned)
    models = ModelSource(PROVIDERS, frozen({"OPENAI_API_KEY": "made-up"}))
    settings = Batch(HARNESS, (), 1, 120, 1)
    run_dir = here / "runs" / batch
    run_dir.mkdir(parents=True)
    with exclusive(batch_lock(run_dir), wait=True):
        setup = Setup(images=build_images(HARNESS), models=models, salt="salt")
        sys.exit(run_batch(run_dir, [chosen], settings, setup))
