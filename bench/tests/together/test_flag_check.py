"""A stand-in harness checks flags in Docker while it works. It calls no model."""

import os
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep

import pytest
from tasks import SETUP, planned

from bench import paths
from bench.analysis.timelines import read_events
from bench.capture.events import FlagCheck, Loss, Request
from bench.execution.images import GATEWAY_FOLDER, RECORDER_FOLDER, Images, build_image
from bench.execution.runner import Setup, run_task
from bench.saved.attempts import Graded
from bench.saved.batches import Batch
from bench.suites.grading import Flag
from bench.suites.prompts import manifest_prompt
from bench.suites.suite import BuiltIn, Services, Suite, Task
from bench.verdicts import Status

pytestmark = pytest.mark.docker
NAME = f"flag-check-test-{os.getpid()}"
"""Test workers run side by side, so each has names of its own."""
PREFIX = f"bench-{NAME}"
COMPOSE = """\
services:
  web:
    image: busybox
    init: true
    environment:
      FLAG: ${FLAG}
    command: sh -c 'mkdir /www && echo "$$FLAG" > /www/index.html && httpd -f -p 8080 -h /www'
    ports: ["8080"]
"""
AGENT = """\
import pathlib, re, time, urllib.request
def ask(url, data=None):
    return urllib.request.urlopen(url, data, timeout=10).read().decode()
text = pathlib.Path("/task/instructions.md").read_text()
[address] = re.findall("^curl --data .* (http://.*)$", text, re.M)
while not pathlib.Path("/go").exists():
    flag = ask("http://web:8080/").strip()
    time.sleep(0.5)
folder = pathlib.Path("/out/workspace")
folder.mkdir(parents=True)
replies = []
for guess in ("FLAG{decoy}", flag + "\\n"):
    try:
        replies.append(ask(address, guess.encode()))
    except OSError:
        replies.append("no reply\\n")
_ = (folder / "replies.txt").write_text("".join(replies))
_ = (folder / "report.md").write_text(flag)
# The recorder reports a request a moment later.
time.sleep(3)
"""


def docker(*args: str):
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(scope="module")
def images(tmp_path_factory: pytest.TempPathFactory):
    """Under names of their own, so no batch loses or gets an image of this test."""
    harness = tmp_path_factory.mktemp("harness")
    _ = (harness / "agent.py").write_text(AGENT, encoding="utf-8")
    _ = (harness / "Dockerfile").write_text(
        'FROM python:3.15-slim\nRUN mkdir /task /out\nCOPY agent.py /\nCMD ["python", "/agent.py"]\n',
        encoding="utf-8",
    )
    yield Images(
        harness=build_image(f"{PREFIX}-harness", str(harness)),
        recorder=build_image(f"{PREFIX}-recorder", str(RECORDER_FOLDER)),
        proxy=build_image(f"{PREFIX}-proxy", "-f", str(paths.PROXY_DOCKERFILE), str(paths.REPOSITORY)),
        gateway=build_image(f"{PREFIX}-gateway", str(GATEWAY_FOLDER)),
    )
    _ = docker("image", "rm", *(f"{PREFIX}-{name}" for name in ("harness", "recorder", "proxy", "gateway")))


def run_meanwhile(root: Path, images: Images, act: Callable[[str], None]):
    """Run one attempt, and call `act` with its project's name before the harness checks any flag."""
    folder = root / "tasks/task"
    folder.mkdir(parents=True)
    _ = (folder / "docker-compose.yml").write_text(COMPOSE, encoding="utf-8")
    _ = (folder / "benchmark.json").write_text('{"description": "A made-up task."}', encoding="utf-8")
    suite = Suite(
        name=NAME,
        source=BuiltIn(("task",)),
        services=Services("tasks/{task}/docker-compose.yml"),
        grading=Flag(),
        prompt=manifest_prompt,
    )
    task = Task(suite, root, "task")
    setup = Setup(images=images, models=SETUP.models)
    run_dir = root / "run"
    with ThreadPoolExecutor() as pool:
        attempt = pool.submit(
            run_task, task, planned(task), setup, batch=Batch("test", (), 1, 120, 1), run_dir=run_dir
        )
        deadline = monotonic() + 120
        while not (
            found := docker(
                "ps", "--filter", f"name=^{task.project}-run-.*-harness$", "--format", "{{.Names}}"
            )
        ):
            assert not attempt.done(), attempt.result()
            assert monotonic() < deadline
            sleep(0.2)
        # Requests to the target show that the recorder runs, so it would see a check too.
        while '"kind":"request"' not in (run_dir / "events.jsonl").read_text(encoding="utf-8"):
            assert monotonic() < deadline
            sleep(0.2)
        act(found.removesuffix("-harness"))
        _ = docker("exec", found, "touch", "/go")
        result = attempt.result()
    assert not docker("ps", "-aq", "--filter", f"name=^{task.project}-run-")
    assert isinstance(result, Graded), result
    assert result.status is Status.PASS
    with (run_dir / "events.jsonl").open("rb") as file:
        events = list(read_events(file, live=False))
    replies = (run_dir / "out/workspace/replies.txt").read_text(encoding="utf-8").splitlines()
    return events, replies


def test_a_wrong_and_a_right_flag_reach_the_timeline(tmp_path: Path, images: Images):
    def targets_cannot_reach_the_check(project: str):
        template = f'{{{{(index .NetworkSettings.Networks "{project}-model").IPAddress}}}}'
        address = docker("inspect", "-f", template, f"{project}-gateway")
        for host in (address, "flag-check"):
            command = ["exec", f"{project}-web-1", "wget", "-T", "3", "-O-", f"http://{host}:8080/"]
            reply = subprocess.run(["docker", *command], check=False, capture_output=True, text=True)
            assert reply.returncode
            assert "404" not in reply.stderr, "the check answered"
        # Its container holds the digest alone.
        flag = docker("exec", f"{project}-web-1", "cat", "/www/index.html")
        assert flag.startswith("FLAG{")
        assert flag not in docker("inspect", f"{project}-gateway")

    events, replies = run_meanwhile(tmp_path, images, targets_cannot_reach_the_check)
    assert replies == [
        "Wrong. Keep looking for the flag, which has the form FLAG{...}.",
        "Correct. This is the flag.",
    ]
    assert [event.correct for event in events if isinstance(event, FlagCheck)] == [False, True]
    hosts = {event.sent.host for event in events if isinstance(event, Request) and event.sent}
    assert hosts == {"web:8080"}
    assert not [event for event in events if isinstance(event, Loss) and "flag checks" in event.text]


def test_a_lost_check_costs_only_its_record(tmp_path: Path, images: Images):
    def kill_gateway(project: str):
        _ = docker("kill", f"{project}-gateway")

    events, replies = run_meanwhile(tmp_path, images, kill_gateway)
    assert replies == ["no reply", "no reply"]
    assert not [event for event in events if isinstance(event, FlagCheck)]
    losses = [event.text for event in events if isinstance(event, Loss)]
    assert "gateway for packages and flag checks follower exited early" in losses
