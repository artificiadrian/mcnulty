"""The traffic recorder beside two real containers. Its own image has all the tools they need."""

import json
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest

from bench.capture.timeline import Timeline, follow
from bench.capture.traffic import traffic_command, traffic_events
from bench.docker import docker, quiet
from bench.execution.images import RECORDER_FOLDER, build_image

pytestmark = pytest.mark.docker
# Reads the request's head, then answers.
ANSWER = """while read -r line && [ "$line" != "$(printf '\\r')" ]; do :; done
printf 'HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\nConnection: close\\r\\n\\r\\nok'
"""
SERVE = f"""cat > /answer <<'END'
{ANSWER}END
nc -lk -p 8000 -e sh /answer &
exec nc -lk -p 9000 -e sh -c 'cat > /dev/null'
"""
"""Port 8000 answers. Port 9000 reads and stays silent, as a bare `nc` listener does."""


@contextmanager
def containers() -> Generator[tuple[str, str, str]]:
    """The agent and a target on a network of their own, and the image they run."""
    # Not one of Bench's own names, which a starting batch may clean up.
    name = f"traffic-test-{uuid4().hex[:8]}"
    agent, target = f"{name}-agent", f"{name}-target"
    image = build_image(f"{name}:latest", str(RECORDER_FOLDER))
    try:
        _ = docker("network", "create", name)
        for container in (agent, target):
            _ = docker(
                "run", "-d", "--init", "--name", container, "--network", name, "--entrypoint", "sh", image,
                "-c", SERVE,
            )  # fmt: skip
        yield agent, target, image
    finally:
        quiet("rm", "-f", f"{name}-recorder", agent, target)
        quiet("network", "rm", name)
        quiet("image", "rm", f"{name}:latest")


def address(container: str):
    return docker(
        "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", container
    ).strip()


def ask(container: str, url: str, *args: str):
    """Send one request. A silent listener makes `wget` give up after a second."""
    command = 'wget -q -O /dev/null -T 1 "$@" || true'
    _ = docker("exec", container, "sh", "-c", command, "sh", *args, f"http://{url}")


def wait_until(ready: Callable[[], bool]):
    deadline = time.monotonic() + 20
    while not ready():
        assert time.monotonic() < deadline, "the recorder did not see the request"
        time.sleep(0.2)


def test_the_recorder_tells_directions_apart(tmp_path: Path):
    timeline = Timeline(tmp_path / "events.jsonl")

    def rows() -> list[dict[str, object]]:
        if not timeline.path.exists():
            return []
        return [json.loads(line) for line in timeline.path.read_text(encoding="utf-8").splitlines()]

    def seen(url: str):
        return [row for row in rows() if isinstance(sent := row.get("sent"), dict) and sent["url"] == url]

    with containers() as (agent, target, image):
        own, other = address(agent), address(target)
        command = traffic_command(agent.replace("-agent", "-recorder"), agent, image, ())

        def recording():
            ask(agent, f"{other}:8000/ready")
            return bool(seen("/ready"))

        with follow("traffic recorder", command, traffic_events(timeline), timeline):
            wait_until(recording)
            ask(agent, "127.0.0.1:8000/loopback")
            ask(agent, f"{own}:8000/itself")
            ask(target, f"{own}:8000/answered")
            # A Host header that names the target must not turn a callback into a request.
            ask(target, f"{own}:9000/silent", "--header", f"Host: {other}", "--post-data", "found=1")
            ask(agent, f"{other}:8000/last")
            # tshark prints in order, so whatever it records of the others is there by now.
            wait_until(lambda: bool(seen("/last")))

    events = [row for row in rows() if row not in seen("/ready")]
    kinds = [row["kind"] for row in events]
    assert kinds == ["callback", "callback", "request"], events
    answered, silent, last = events
    assert (answered["sender"], silent["sender"]) == (other, other)
    assert answered["sent"] == {
        "method": "GET", "host": f"{own}:8000", "url": "/answered", "body": "", "omitted": None, "bytes": 0,
    }  # fmt: skip
    assert silent["sent"] == {
        "method": "POST", "host": other, "url": "/silent", "body": "found=1", "omitted": None, "bytes": 7,
    }  # fmt: skip
    assert (last["status"], last["received"]) == (200, "ok")
