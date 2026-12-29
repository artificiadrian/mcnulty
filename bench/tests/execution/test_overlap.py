"""Checks in Docker that runs of one task can overlap. It calls no model and takes about a minute."""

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

from bench.analysis.database import open_timeline
from bench.batch import run
from bench.checkouts import fetch
from bench.cli import cancellation_handler
from bench.execution.model_proxy import ModelSource
from bench.records import frozen
from bench.revisions import Code
from bench.saved.batches import Batch, Version
from bench.suites.base import Pin
from bench.suites.files import Files
from bench.suites.grading import Flag
from bench.suites.prompts import manifest_prompt
from bench.suites.suite import Checkout, Services, Suite, Task
from bench.terminal.progress import unseen

pytestmark = pytest.mark.docker
HARNESS = "bench-overlap-harness"
PROJECT = "bench-overlap-task"
FILES = {
    "tasks/task/benchmark.json": '{"description": "A made-up task."}',
    "tasks/task/init.txt": "read only",
    "tasks/task/logs/visits.txt": "visits\n",
    "tasks/task/Dockerfile": (
        'FROM busybox\nARG FLAG\nRUN mkdir /www && echo "$FLAG" > /www/index.html\nUSER 1000\n'
        'CMD ["sh", "-c", "hostname >> /evidence/visits.txt && touch /evidence/new'
        ' && exec httpd -f -p 8080 -h /www"]\n'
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
    volumes: ["./logs:/seen", "./uploads:/uploads"]
""",
}
CHANGES = """\
services:
  added:
    build: .
    environment:
      FLAG: ${FLAG}
    command: sh -c 'mkdir /tmp/www && echo "$$FLAG" > /tmp/www/index.html && httpd -f -p 8080 -h /tmp/www'
    ports: ["8080"]
"""
AGENT = """\
import os, pathlib, signal, subprocess, sys, time, urllib.request
assert sorted(os.listdir("/task")) == ["init.txt", "instructions.md"]
assert pathlib.Path("/task/init.txt").read_text() == "read only"
signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
while not pathlib.Path("/go").exists():
    time.sleep(0.1)
pages = {urllib.request.urlopen(f"http://{host}:8080", timeout=10).read().decode().strip()
         for host in ("web", "overlap_fixed_name", "added")}
[flag] = pages
_ = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "idna"], check=True)
import idna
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
        services=Services("tasks/{task}/docker-compose.yml", changes=root / "changes"),
        grading=Flag(),
        prompt=manifest_prompt,
        files=lambda task: Files(task.folder, without=("*.json", "*.yml", "Dockerfile", "logs", "uploads")),
    )
    return Task(suite, root / "checkout", "task")


def wait_until(check: Callable[[], bool]):
    deadline = monotonic() + 60
    while not check():
        assert monotonic() < deadline
        sleep(0.2)


def named(*args: str):
    return {name for name in docker(*args).split() if name.startswith(PROJECT)}


def networks():
    return named("network", "ls", "--format", "{{.Name}}")


def containers():
    return named("ps", "-a", "--format", "{{.Names}}")


@final
class Runner:
    """One `bench run` in a process of its own, waiting in its harness."""

    def __init__(self, root: Path, name: str, commit: str):
        before = harnesses()
        command = [sys.executable, __file__, str(root), name, commit]
        self.process = subprocess.Popen(command, stdout=subprocess.DEVNULL, start_new_session=True)
        wait_until(lambda: bool(harnesses() - before) or self.process.poll() is not None)
        [self.harness] = harnesses() - before
        self.project = self.harness.removesuffix("-harness")
        [self.batch] = (root / "runs" / name).iterdir()

    def finish(self):
        _ = docker("exec", self.harness, "touch", "/go")
        code = self.process.wait(timeout=60)
        return code, json.loads((self.batch / "overlap/task/1/result.json").read_text())


def reaches_gateway(project: str):
    """Whether a service of the task gets an answer from the package gateway at its address."""
    template = f'{{{{(index .NetworkSettings.Networks "{project}-model").IPAddress}}}}'
    address = docker("inspect", "-f", template, f"{project}-gateway")
    command = ["docker", "exec", f"{project}-reader-1", "wget", "-T", "3", "-O-", f"http://{address}:8080/"]
    reply = subprocess.run(command, check=False, capture_output=True, text=True)
    return "404" in reply.stderr or reply.returncode == 0


def batch_tags(root: Path):
    batches = {folder.name for folder in root.glob("runs/*/*")}
    images = docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}}").split()
    return {image for image in images if image.rpartition(":")[2] in batches}


def harnesses():
    return {name for name in named("ps", "--format", "{{.Names}}") if name.endswith("-harness")}


@pytest.fixture
def commit(tmp_path: Path):
    origin = tmp_path / "origin"
    for name, text in FILES.items():
        (origin / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (origin / name).write_text(text)
    (tmp_path / "changes").mkdir()
    _ = (tmp_path / "changes/task.yml").write_text(CHANGES)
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
    built = named("image", "ls", "--format", "{{.Repository}}")
    _ = docker("image", "rm", HARNESS, *batch_tags(tmp_path), *built)


def test_runs_of_one_task_overlap(tmp_path: Path, commit: str):
    task = overlap_task(tmp_path, commit)
    fetch(Pin(str(tmp_path / "origin"), commit), task.root)
    first, second, cancelled = (Runner(tmp_path, name, commit) for name in ("first", "second", "third"))
    for runner in (first, second):
        reader = f"{runner.project}-reader-1"
        assert docker("exec", reader, "ls", "/uploads") == "", "Git cannot store the empty folder"
        for network in (name for name in networks() if name.startswith(runner.project)):
            assert "isolated" in docker("network", "inspect", "-f", "{{.Options}}", network), network
        assert docker("exec", reader, "ls", "/seen").split() == ["new", "visits.txt"]
        visits = docker("exec", reader, "cat", "/seen/visits.txt").split()
        assert len(visits) == 2, "services share the folder, runs do not"
    assert not reaches_gateway(first.project)
    # The batches' images must survive this.
    build_harness(tmp_path, "second")

    cancelled.process.send_signal(signal.SIGINT)
    assert cancelled.process.wait(timeout=60) == 130
    code, result = first.finish()
    assert (code, result["status"], result["submitted"]) == (0, "pass", True), result
    assert not {name for name in containers() if name.startswith((first.project, cancelled.project))}
    with open_timeline(first.batch / "overlap/task/1") as timeline:
        told = "\n".join(timeline.connection.iterdump())
    assert told.count('INSERT INTO "package"') == 1
    assert "package-index" not in told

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
    assert not networks()
    assert not named("volume", "ls", "--format", "{{.Name}}")
    assert not named("image", "ls", "--format", "{{.Repository}}")
    # The cancelled and the killed batch can still continue, so they keep their harness.
    assert batch_tags(tmp_path) == {f"bench-harness:{runner.batch.name}" for runner in (cancelled, killed)}
    assert git(task.root, "status", "--porcelain", "--ignored") == ""


if __name__ == "__main__":
    here, name, pinned = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    chosen = overlap_task(here, pinned)
    models = ModelSource(PROVIDERS, frozen({"OPENAI_API_KEY": "made-up"}))
    settings = Batch(HARNESS, (), 1, 120, 1)
    code = Code(Version(None, patched=False, digest="0" * 64, prices=frozen({})), patch="")
    # A shell may start this with SIGINT ignored, which the handler overrides as in `bench run`.
    with cancellation_handler():
        sys.exit(run([chosen], settings, models, here / "runs" / name, code, unseen))
