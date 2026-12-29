"""One timeline per run, `events.jsonl`, of everything Bench sees from outside the harness.

Each source turns one program's output into events: `model_events` the model proxy's log, `traffic` the
traffic recorder's packets, and this module Docker's own events and the package gateway's log. None of them
asks the harness, so code in it cannot hide or change them.
"""

import logging
import subprocess
from bisect import bisect_right, insort
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock, Thread, current_thread
from typing import IO, Annotated, final

from pydantic import Field, TypeAdapter, ValidationError

from bench.capture.events import FlagCheck, Loss, Package, State, TimelineEvent, now
from bench.records import Record

logger = logging.getLogger(__name__)


@final
class Timeline:
    def __init__(self, path: Path):
        self.path = path
        self.lock = RLock()
        self._retired: set[Thread] = set()
        self.broken = False
        """Set by the first failed write. Nothing follows it, so the file itself shows that it is cut."""
        self.first_incident: str | None = None
        self._asked: list[datetime] = []

    def begin_turn(self, asked: datetime):
        with self.lock:
            insort(self._asked, asked)

    def turn_at(self, time: datetime):
        """How many turns had begun, by the clock that also assigns traffic to turns on the page."""
        with self.lock:
            return bisect_right(self._asked, time)

    def retire(self, reader: Thread):
        with self.lock:
            self._retired.add(reader)

    def retired(self):
        return current_thread() in self._retired

    def add(self, event: TimelineEvent):
        line = event.model_dump_json()
        with self.lock:
            if self.retired():
                return
            if isinstance(event, State) and event.bad and self.first_incident is None:
                self.first_incident = f"{event.service} {event.text}"
            self.append(line)

    def append(self, line: str):
        with self.lock:
            if self.broken or self.retired():
                return
            try:
                with self.path.open("a", encoding="utf-8") as file:
                    print(line, file=file)
            except OSError:
                self.broken = True
                logger.warning("%s could not be written", self.path)

    def loss(self, text: str):
        logger.warning("%s", text)
        self.add(Loss(time=now(), text=text))


FOLLOW_SECONDS = 1


def problem(error: Exception):
    """What is wrong with a line. Leaves out messages, because they can quote the line and so run output."""
    name = type(error).__name__
    if not isinstance(error, ValidationError):
        return name
    rows = error.errors(include_url=False, include_context=False, include_input=False)
    return f"{name}: " + ", ".join(" ".join((*map(str, row["loc"]), row["type"])) for row in rows[:3])


@contextmanager
def follow(
    source: str,
    command: list[str],
    handle: Callable[[str], None],
    timeline: Timeline,
    copy: Path | None = None,
    errors: IO[bytes] | None = None,
):
    """Observation must never hold up grading or cleanup. `source` names the program in reported losses.
    `errors` receives what the program writes to stderr."""
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=errors or subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except OSError:
        timeline.loss(f"{source} follower could not start")
        yield
        return

    def read():
        output: IO[str] | None = process.stdout
        assert output is not None  # noqa: S101 - PIPE always sets it
        with output:
            for number, line in enumerate(output, 1):
                if copy:
                    try:
                        with copy.open("a", encoding="utf-8") as file:
                            # After opening, a replacement leaves the handle on the old file.
                            with timeline.lock:
                                if timeline.retired():
                                    return
                            _ = file.write(line)
                    except OSError:
                        timeline.loss(f"{source} line {number} copy failed")
                # A cut in a live stream can leave a partial record for final reconciliation.
                if timeline.retired():
                    return
                if line.endswith("\n"):
                    try:
                        handle(line)
                    except Exception as error:
                        timeline.loss(f"{source} line {number} unreadable ({problem(error)})")

    thread = Thread(target=read, daemon=True)
    thread.start()
    try:
        yield
    finally:
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    _ = process.wait(timeout=FOLLOW_SECONDS)
                except subprocess.TimeoutExpired:
                    process.kill()
                    _ = process.wait(timeout=FOLLOW_SECONDS)
                    timeline.loss(f"{source} follower did not stop")
            elif process.returncode or copy is None:
                timeline.loss(f"{source} follower exited early")
            thread.join(FOLLOW_SECONDS)
        finally:
            if thread.is_alive():
                timeline.retire(thread)
                timeline.loss(f"{source} reader stalled")


TARGET_ACTIONS = {
    "die": ("stopped with exit code {code}", True),
    "oom": ("ran out of memory", True),
    "health_status: unhealthy": ("is unhealthy", True),
    "start": ("started", False),
    "health_status: healthy": ("is healthy", False),
}
"""Docker event actions of a task's services: what each says about the service, and whether it is an
incident. A filter on `health_status` gets both health actions."""


def target_command(project: str, since: datetime):
    filters = dict.fromkeys(action.partition(":")[0] for action in TARGET_ACTIONS)
    return [
        "docker", "events", "--since", str(since.timestamp()), "--format", "{{json .}}",
        "--filter", f"label=com.docker.compose.project={project}",
        *(part for name in filters for part in ("--filter", f"event={name}")),
    ]  # fmt: skip


GATEWAY_EVENT: TypeAdapter[Package | FlagCheck] = TypeAdapter(
    Annotated[Package | FlagCheck, Field(discriminator="kind")]
)


def gateway_events(timeline: Timeline):
    """Handle the package gateway's log, which holds one line per downloaded file or checked flag."""

    def handle(line: str):
        timeline.add(GATEWAY_EVENT.validate_json(line))

    return handle


class Actor(Record):
    attributes: frozendict[str, str] = Field(alias="Attributes")


class DockerEvent(Record):
    action: str = Field(alias="Action")
    actor: Actor = Field(alias="Actor")
    time_nano: int = Field(alias="timeNano")


def target_events(timeline: Timeline):
    """Handle Docker's events for the task's services, which are all up when the harness starts."""

    def handle(line: str):
        row = DockerEvent.model_validate_json(line)
        attributes = row.actor.attributes
        service = attributes["com.docker.compose.service"]
        if (action := TARGET_ACTIONS.get(row.action)) is None:
            return
        text, bad = action
        state = text.format(code=attributes.get("exitCode"))
        timeline.add(
            State(time=datetime.fromtimestamp(row.time_nano / 1e9, UTC), service=service, text=state, bad=bad)
        )

    return handle
