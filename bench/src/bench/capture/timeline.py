"""One timeline per run, an SQLite file of everything Bench sees from outside the harness.

Each source turns one program's output into events: `model_events` the model proxy's log, `traffic` the
traffic recorder's packets, and this module Docker's own events and the package gateway's log. None of them
asks the harness, so code in it cannot hide or change them.
"""

import logging
import os
import sqlite3
import subprocess
from bisect import bisect_right, insort
from collections.abc import Callable, Iterable
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import RLock, Thread, current_thread
from typing import IO, Annotated, assert_never, final

from pydantic import Field, TypeAdapter, ValidationError

from bench.capture import events
from bench.capture.events import (
    ExchangeGroup,
    FlagCheck,
    Gap,
    GapKind,
    Package,
    State,
    TimelineEvent,
    TurnEvent,
    now,
)
from bench.capture.layout import FINISHED, LIVE, Part, Stage, create
from bench.records import Record

logger = logging.getLogger(__name__)

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MILLISECOND = timedelta(milliseconds=1)


def lost_with(event: TimelineEvent):
    """What is missing when an event cannot be stored."""
    match event:
        case events.Request() | events.Callback():
            return GapKind.TRAFFIC
        case TurnEvent() | events.Refused() | events.FlagSeen():
            return GapKind.MODEL
        case State():
            return GapKind.SERVICES
        case Package() | FlagCheck():
            return GapKind.GATEWAY
        case _:
            return GapKind.OTHER


class StorageError(Exception):
    """The tables cannot hold an event. The text says why, without any of its content."""


def lost(event: TimelineEvent, error: StorageError):
    """What stands in the timeline instead of the event."""
    detail = f"{type(event).__name__} could not be stored: {error}"
    return Gap(time=event.time, kind=lost_with(event), detail=detail)


@dataclass(frozen=True, slots=True)
class OpenTurn:
    """What the writer must know of a turn to place what comes later."""

    row: int
    calls: list[int] = field(default_factory=list)
    """The rows of its calls."""
    answered: set[int] = field(default_factory=set)
    """The rows of the calls that have an output."""

    def take_call(self, index: int | None):
        """The row of the call at `index`, unless it already has an output."""
        if index is None or not 0 <= index < len(self.calls) or self.calls[index] in self.answered:
            return None
        self.answered.add(self.calls[index])
        return self.calls[index]


@final
class Writer:
    """Turns events into rows of a live timeline."""

    def __init__(self, path: Path):
        self.connection = create(path)
        self.last = 0
        """The id given out last. All tables share the counter."""
        self.turns: dict[int, OpenTurn] = {}
        """By the proxy's number of the request."""
        self.models: dict[tuple[str | None, str], int] = {}

    def write(self, items: Iterable[TimelineEvent | ExchangeGroup]):
        """Write what belongs together, all or nothing. Returns the row of each item."""
        _ = self.connection.execute("BEGIN")
        rows = [self._store(item) for item in items]
        _ = self.connection.execute("COMMIT")
        return rows

    def _store(self, item: TimelineEvent | ExchangeGroup):
        try:
            return self.insert(item)
        except StorageError as error:
            if isinstance(item, ExchangeGroup):
                # The requests that refer to it leave a gap each.
                return 0
            return self.insert(lost(item, error))

    def insert(self, item: TimelineEvent | ExchangeGroup):
        """Returns the item's row. Raises `StorageError` when the tables cannot hold it."""
        try:
            return self._insert(item)
        except sqlite3.IntegrityError as error:
            # It names the broken rule and no value.
            raise StorageError(str(error)) from error
        except (OverflowError, UnicodeEncodeError) as error:
            raise StorageError(type(error).__name__) from error

    def _row(self, table: str, **values: object):
        self.last += 1
        self._add(table, id=self.last, **values)
        return self.last

    def _add(self, table: str, **values: object):
        columns = ", ".join(f'"{name}"' for name in values)
        marks = ", ".join("?" * len(values))
        # Only names from this file enter the statement.
        _ = self.connection.execute(
            f'INSERT INTO "{table}" ({columns}) VALUES ({marks})',  # noqa: S608
            tuple(values.values()),
        )

    def _insert(self, item: TimelineEvent | ExchangeGroup) -> int:
        if isinstance(item, ExchangeGroup):
            return self._row(
                "exchange_group", method=item.method, host=item.host, path=item.path, status=item.status,
                type=item.type, alike=item.alike,
            )  # fmt: skip
        time = (item.time - EPOCH) // MILLISECOND
        match item:
            case events.Request(sent=sent, received=received):
                return self._row(
                    "request", time=time, group=item.group, url=item.url, ms=item.ms,
                    sent_bytes=sent and sent.bytes, received_bytes=received.bytes,
                    sent=(sent and sent.text) or None, received=received.text or None,
                    sent_omitted=sent and sent.omitted, received_omitted=received.omitted,
                )  # fmt: skip
            case events.Callback(body=body):
                return self._row(
                    "callback", time=time, sender=str(item.sender), method=item.method, host=item.host,
                    url=item.url, bytes=body.bytes, body=body.text or None, omitted=body.omitted,
                    sample=item.sample,
                )  # fmt: skip
            case TurnEvent():
                return self._insert_model(item, time)
            case Gap():
                return self._row("gap", time=time, kind=item.kind, count=item.count, detail=item.detail)
            case events.Refused():
                return self._row("refusal", time=time, status=item.status, code=item.code, text=item.text)
            case events.FlagSeen():
                turn = self.turns.get(item.turn) if item.turn is not None else None
                return self._row(
                    "flag_seen", time=time, turn=turn and turn.row, source=item.source, spent=item.spent,
                    uncertain=item.uncertain,
                )  # fmt: skip
            case Package():
                return self._row("package", time=time, file=item.file, bytes=item.size)
            case FlagCheck():
                return self._row("flag_check", time=time, correct=item.correct)
            case State():
                return self._row(
                    "service_state", time=time, service=item.service, text=item.text, bad=item.bad
                )
            case events.Preparing():
                return self._row("stage", name=Stage.PREPARING, time=time)
            case events.ServicesReady():
                row = self._row("stage", name=Stage.SERVICES_READY, time=time)
                for address in item.targets:
                    self._add("target", address=address)
                return row
            case events.FilesGiven():
                for file in item.files:
                    self._add("given_file", name=file.name, bytes=file.size)
                return self.last
            case events.HarnessStarted():
                return self._row(
                    "harness_start", time=time, directions=item.directions, flag_check=item.flag_check
                )
            case events.HarnessEnded():
                return self._row("harness_end", time=time, exit_code=item.exit_code, timed_out=item.timed_out)
            case events.Finished():
                return self._row("finish", time=time, status=item.status, text=item.text)
            case _:
                assert_never(item)

    def _insert_model(self, item: TurnEvent, time: int):
        if isinstance(item, events.Asked):
            model = self._model(item.provider, item.model) if item.model is not None else None
            row = self._row("turn", request=item.turn, time=time, model=model)
            self.turns[item.turn] = OpenTurn(row)
            return row
        turn = self.turns.get(item.turn)
        if turn is None:
            message = "its question is not recorded"
            raise StorageError(message)
        match item:
            case events.Replied():
                return self._row(
                    "reply", turn=turn.row, time=time, usd=item.usd, total_usd=item.total_usd,
                    input_tokens=item.input_tokens, output_tokens=item.output_tokens,
                )  # fmt: skip
            case events.ModelFailed():
                return self._row(
                    "failure", turn=turn.row, time=time, usd=item.usd, status=item.status, text=item.text
                )
            case events.Thought() | events.ModelText():
                part = Part.THOUGHT if isinstance(item, events.Thought) else Part.ANSWER
                return self._row(
                    "message", turn=turn.row, time=time, part=part, choice=item.choice, text=item.text
                )
            case events.Call():
                row = self._row(
                    "call", turn=turn.row, time=time, choice=item.choice, name=item.name,
                    call_id=item.call_id, text=item.text, language=item.language,
                )  # fmt: skip
                turn.calls.append(row)
                return row
            case events.Output():
                return self._row(
                    "output", turn=turn.row, time=time, call=turn.take_call(item.call_index),
                    call_id=item.call_id, text=item.text,
                )  # fmt: skip
            case events.Compacted():
                row = self._row("compaction", turn=turn.row, time=time, notes=item.notes)
                for position, number in enumerate(item.keep):
                    self._add("kept_call", compaction=row, position=position, number=number)
                return row
            case _:
                message = f"no table for {type(item).__name__}"
                raise TypeError(message)

    def _model(self, provider: str | None, name: str):
        key = (provider, name)
        if key not in self.models:
            self.models[key] = self._row("model", provider=provider, name=name)
        return self.models[key]


class CopyError(Exception):
    """The finished file does not hold what the live one does."""


def check_copy(source: sqlite3.Connection, copy: Path):
    with closing(sqlite3.connect(f"{copy.absolute().as_uri()}?mode=ro", uri=True, autocommit=True)) as other:
        if other.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            message = "the finished file is damaged"
            raise CopyError(message)
        names: list[tuple[str]] = source.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table'"
        ).fetchall()
        for (name,) in names:
            count = f'SELECT count(*) FROM "{name}"'  # noqa: S608 - a name from the file's own schema
            if source.execute(count).fetchone() != other.execute(count).fetchone():
                message = f"the finished file lacks rows of {name}"
                raise CopyError(message)


def finish(connection: sqlite3.Connection, folder: Path):
    """Leave a live timeline as a plain file in `folder`. Raises `sqlite3.Error`, `OSError` or `CopyError`."""
    temporary = folder / "timeline.tmp.db"
    try:
        temporary.unlink(missing_ok=True)
        _ = connection.execute("VACUUM INTO ?", (str(temporary),))
        check_copy(connection, temporary)
        with temporary.open("rb") as file:
            os.fsync(file.fileno())
        # Readers take this file once it exists, so the live one may only go after it.
        _ = temporary.replace(folder / FINISHED)
    finally:
        temporary.unlink(missing_ok=True)


@final
class Timeline:
    def __init__(self, folder: Path):
        self.folder = folder
        self.path = folder / LIVE
        self.lock = RLock()
        self._retired: set[Thread] = set()
        self._writer: Writer | None = None
        self.closed = False
        """Set at the end, and by the first failed write. Nothing follows it, so a file without its last row
        shows that it is cut."""
        self.first_incident: str | None = None
        self._asked: list[datetime] = []

    def turn_at(self, time: datetime):
        """How many turns had begun, by the clock that also assigns traffic to turns on the page."""
        with self.lock:
            return bisect_right(self._asked, time)

    def retire(self, reader: Thread):
        with self.lock:
            self._retired.add(reader)

    def retired(self):
        return current_thread() in self._retired

    def add(self, item: TimelineEvent | ExchangeGroup):
        """Returns the item's row, for others that refer to it. Without a file to write to, it is 0."""
        return next(iter(self.add_together([item])), 0)

    def add_together(self, items: Iterable[TimelineEvent | ExchangeGroup]) -> list[int]:
        """Write what belongs together, all or nothing. Returns the row of each item."""
        items = tuple(items)
        with self.lock:
            if self.retired():
                return []
            for item in items:
                if isinstance(item, State) and item.bad and self.first_incident is None:
                    self.first_incident = f"{item.service} {item.text}"
                elif isinstance(item, events.Asked):
                    insort(self._asked, item.time)
            if self.closed or not items:
                return []
            try:
                self._writer = self._writer or Writer(self.path)
                return self._writer.write(items)
            except (sqlite3.Error, OSError) as error:
                logger.warning("%s could not be written: %s", self.path, error)
                self.close()
                return []

    def gap(self, kind: GapKind, detail: str, count: int = 1):
        logger.warning("%s", detail)
        _ = self.add(Gap(time=now(), kind=kind, count=count, detail=detail))

    def close(self):
        """Stop writing. What was written stays."""
        with self.lock:
            self.closed = True
            if self._writer:
                self._writer.connection.close()
                self._writer = None

    def finish(self):
        """Leave the whole timeline as one plain file. If that fails, the live file stays, which holds the
        same. The dashboard can have it open meanwhile."""
        with self.lock:
            if self._writer is None:
                return
            try:
                finish(self._writer.connection, self.folder)
            except (sqlite3.Error, OSError, CopyError) as error:
                logger.warning("%s stays, because it could not be finished: %s", self.path, error)
                self.close()
                return
            self.close()
            for suffix in ("", "-wal", "-shm"):
                self.path.with_name(f"{LIVE}{suffix}").unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class Source:
    """A program whose output Bench follows."""

    name: str
    missing: GapKind
    """What is lost while it does not run."""
    unreadable: GapKind
    """What is lost with a line of it."""


MODEL_LOG = Source("model.jsonl", GapKind.MODEL, GapKind.MODEL)
TRAFFIC_RECORDER = Source("traffic recorder", GapKind.TRAFFIC, GapKind.REQUESTS)
TARGET_EVENTS = Source("target events", GapKind.SERVICES, GapKind.SERVICES)
PACKAGE_GATEWAY = Source("package gateway", GapKind.GATEWAY, GapKind.GATEWAY)
FLAG_GATEWAY = Source("gateway for packages and flag checks", GapKind.GATEWAY, GapKind.GATEWAY)
"""The same gateway when it also checks flags. A reported gap then says what may be missing."""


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
    source: Source,
    command: list[str],
    handle: Callable[[str], None],
    timeline: Timeline,
    copy: Path | None = None,
    errors: IO[bytes] | None = None,
):
    """Observation must never hold up grading or cleanup.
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
        timeline.gap(source.missing, f"{source.name} follower could not start")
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
                        timeline.gap(source.unreadable, f"{source.name} line {number} copy failed")
                # A cut in a live stream can leave a partial record for final reconciliation.
                if timeline.retired():
                    return
                if line.endswith("\n"):
                    try:
                        handle(line)
                    except Exception as error:
                        timeline.gap(
                            source.unreadable, f"{source.name} line {number} unreadable ({problem(error)})"
                        )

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
                    timeline.gap(source.missing, f"{source.name} follower did not stop")
            elif process.returncode or copy is None:
                timeline.gap(source.missing, f"{source.name} follower exited early")
            thread.join(FOLLOW_SECONDS)
        finally:
            if thread.is_alive():
                timeline.retire(thread)
                timeline.gap(source.missing, f"{source.name} reader stalled")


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
        _ = timeline.add(GATEWAY_EVENT.validate_json(line))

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
        _ = timeline.add(
            State(time=datetime.fromtimestamp(row.time_nano / 1e9, UTC), service=service, text=state, bad=bad)
        )

    return handle
