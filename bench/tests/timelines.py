"""Made-up events and results for the dashboard tests."""

import sqlite3
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, final

from pydantic import TypeAdapter
from saved import saved

from bench.analysis.database import Database, open_timeline
from bench.analysis.digest import digest
from bench.analysis.exchanges import list_callbacks, list_requests, open_requests
from bench.analysis.opened import Opened, open_turn
from bench.analysis.story import Story
from bench.analysis.timelines import read_story
from bench.capture import events
from bench.capture.events import Body, Callback, Event, ExchangeGroup, Gap, GapKind, Request, TimelineEvent
from bench.capture.layout import FINISHED
from bench.capture.sampling import path_likeness
from bench.capture.timeline import Timeline
from bench.contract import Answer
from bench.conversion.old_gaps import kind_of, size_of
from bench.dashboard.turns import show_turn
from bench.verdicts import Status

BATCH = "20261218-070000-000000"


OLDER = "20261218-060000-000000"


START = datetime(2026, 12, 18, 7, tzinfo=UTC)


def found[T](value: T | None) -> T:
    """What a lookup that must succeed returned."""
    assert value is not None
    return value


@dataclass(frozen=True, slots=True)
class Exchange:
    """A request with what its group holds. `put` finds or adds the group."""

    time: datetime
    method: str | None
    host: str | None
    url: str | None
    status: int
    type: str
    ms: float | None
    sent: Body | None
    received: Body
    likeness: str = ""
    """Equal for similar answers."""
    alike: bool = True


type Item = TimelineEvent | Exchange

KINDS: dict[str, type[Event]] = {
    "preparing": events.Preparing,
    "services_ready": events.ServicesReady,
    "files_given": events.FilesGiven,
    "harness_started": events.HarnessStarted,
    "harness_ended": events.HarnessEnded,
    "finished": events.Finished,
    "flag_seen": events.FlagSeen,
    "asked": events.Asked,
    "replied": events.Replied,
    "thought": events.Thought,
    "answer": events.ModelText,
    "failed": events.ModelFailed,
    "refused": events.Refused,
    "call": events.Call,
    "output": events.Output,
    "compacted": events.Compacted,
    "package": events.Package,
    "flag_check": events.FlagCheck,
    "state": events.State,
}
EVENT: TypeAdapter[TimelineEvent] = TypeAdapter(TimelineEvent)


def moment(second: float):
    return START + timedelta(seconds=second)


def event(second: float, kind: str, **data: object) -> TimelineEvent:
    return EVENT.validate_python(KINDS[kind].model_validate({"time": moment(second), **data}))


def replied(second: float, turn: int = 1):
    return event(second, "replied", turn=turn, usd=0.5, total_usd=0.5, input_tokens=10, output_tokens=0)


def asked(second: float, turn: int = 1):
    return event(second, "asked", turn=turn)


def request(second: float, url: str, status: int, body: str = "", received: str = "", **more: Any):
    return Exchange(
        time=moment(second), method="GET", host="web:80", url=url, status=status, type="text/plain", ms=1.0,
        sent=Body(text=body, bytes=len(body)), received=Body(text=received, bytes=len(received)),
        **more,
    )  # fmt: skip


def unrecorded(second: float, status: int):
    """A request whose start came before the recorder was ready."""
    return Exchange(
        time=moment(second), method=None, host=None, url=None, status=status, type="", ms=None, sent=None,
        received=Body(),
    )  # fmt: skip


def callback(second: float, url: str, body: str = ""):
    return Callback(
        time=moment(second), sender=ip_address("10.0.0.2"), method="POST", host="agent:9000", url=url,
        body=Body(text=body, bytes=len(body)),
    )  # fmt: skip


@final
class Recording:
    """Writes made-up items into a timeline."""

    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        self.timeline = Timeline(folder)
        self.groups: dict[tuple[object, ...], int] = {}

    def put(self, *items: Item):
        """Returns the row of the last one."""
        row = 0
        for item in items:
            row = self.timeline.add(self._request(item) if isinstance(item, Exchange) else item)
        return row

    def _request(self, item: Exchange):
        path = path_likeness(item.url) if item.url is not None else None
        group = ExchangeGroup(
            method=item.method, host=item.host, path=path, status=item.status, type=item.type,
            alike=item.alike,
        )  # fmt: skip
        key = (self.timeline.turn_at(item.time), group, item.likeness)
        if key not in self.groups:
            self.groups[key] = self.timeline.add(group)
        return Request(
            time=item.time, group=self.groups[key], url=item.url, ms=item.ms, sent=item.sent,
            received=item.received,
        )  # fmt: skip


def record(folder: Path, items: Iterable[Item]):
    """A finished timeline."""
    recording = Recording(folder)
    _ = recording.put(*items)
    recording.timeline.finish()
    return folder / FINISHED


def rerecord(folder: Path, items: Iterable[Item]):
    """Another timeline in place of the finished one."""
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent) as other:
        return record(Path(other), items).replace(folder / FINISHED)


def tell(items: Iterable[Item], *, live: bool = True):
    """The story of these items, written and read again."""
    items = tuple(items)
    if not items:
        return Story()
    with TemporaryDirectory() as folder:
        _ = record(Path(folder), items)
        return read_story(Path(folder), live=live)


@contextmanager
def opened(items: Iterable[Item], number: int = 1):
    """A turn of these items, opened."""
    with TemporaryDirectory() as folder:
        _ = record(Path(folder), items)
        story = read_story(Path(folder))
        with open_timeline(Path(folder)) as database:
            yield database, found(open_turn(database, number, story.turns[number - 1].revision))


def list_traffic(database: Database, turn: Opened):
    return list_requests(database, turn), found(list_callbacks(database, turn, first=0, limit=100)).callbacks


def details(folder: Path):
    """All turns of a run as the page shows them once opened."""
    return each_turn(folder, show_turn)


def traffic(folder: Path):
    """The requests and the callbacks of each turn as the page lists them."""
    return each_turn(folder, list_traffic)


def each_turn[T](folder: Path, look: Callable[[Database, Opened], T]):
    turns = read_story(folder).turns
    with open_timeline(folder) as database:
        return tuple(
            look(database, found(open_turn(database, turn.facts.number, turn.revision))) for turn in turns
        )


NAMES = {
    "turn": "asked",
    "reply": "replied",
    "failure": "failed",
    "refusal": "refused",
    "compaction": "compacted",
    "service_state": "state",
}
"""The events whose tables have another name."""


def rows(folder: Path) -> list[dict[str, Any]]:
    """What a timeline holds, in order of arrival, by column.

    A row's `kind` is its event's, and its `turn` is the proxy's number.
    """
    found: list[dict[str, Any]] = []
    with open_timeline(folder) as database:
        connection = database.connection
        connection.row_factory = sqlite3.Row
        schema = connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'").fetchall()
        turns = dict(tuple(row) for row in connection.execute("SELECT id, request FROM turn"))
        models = {row["id"]: dict(row) for row in connection.execute("SELECT * FROM model")}
        groups = {row["id"]: dict(row) for row in connection.execute("SELECT * FROM exchange_group")}
        for (name,) in schema:
            for row in connection.execute(f'SELECT * FROM "{name}"').fetchall():  # noqa: S608
                columns = dict(row)
                if "id" not in columns or name in ("model", "exchange_group"):
                    continue
                match name:
                    case "turn":
                        columns["turn"] = columns.pop("request")
                        columns |= {"provider": None, "model": None}
                        if model := models.get(row["model"]):
                            columns |= {"provider": model["provider"], "model": model["name"]}
                    case "request":
                        columns = groups[row["group"]] | columns
                    case "compaction":
                        kept = "SELECT number FROM kept_call WHERE compaction = ? ORDER BY position"
                        columns["keep"] = [number for (number,) in connection.execute(kept, (row["id"],))]
                    case "gap":
                        columns["lost"] = columns.pop("kind")
                    case _:
                        pass
                if name != "turn" and columns.get("turn"):
                    columns["turn"] = turns[columns["turn"]]
                kind = columns.get("part") or (row["name"] if name == "stage" else NAMES.get(name, name))
                found.append(columns | {"kind": kind})
    return sorted(found, key=lambda row: row["id"])


@dataclass(frozen=True, slots=True)
class Saved:
    """A request as it was saved."""

    row: int
    group: int
    url: str | None
    status: int
    sent: Body | None
    received: Body


def requests(folder: Path):
    """The saved requests of each turn, in order of arrival. Those of a run without a turn are one more."""
    counts = [0, *(row["time"] for row in rows(folder) if row["kind"] == "asked")]
    found: list[list[Saved]] = [[] for _ in counts]
    for row in rows(folder):
        if row["kind"] != "request":
            continue
        sent = Body(text=row["sent"] or "", omitted=row["sent_omitted"], bytes=row["sent_bytes"] or 0)
        received = Body(
            text=row["received"] or "", omitted=row["received_omitted"], bytes=row["received_bytes"]
        )
        number = max(sum(time <= row["time"] for time in counts) - 1, 1 if len(counts) > 1 else 0)
        found[number].append(
            Saved(row["id"], row["group"], row["url"], row["status"], sent if row["url"] else None, received)
        )
    return found[1:] or found


def table(folder: Path, name: str):
    with open_timeline(folder) as database:
        return database.connection.execute(f'SELECT * FROM "{name}"').fetchall()  # noqa: S608


def show(items: Iterable[Item], number: int = 1):
    with opened(items, number) as (database, turn):
        return show_turn(database, turn)


def show_requests(items: Iterable[Item], *, first: int = 0, limit: int = 100, **more: Any):
    with opened(items) as (database, turn):
        return found(open_requests(database, turn, first=first, limit=limit, **more))


def show_callbacks(items: Iterable[Item]):
    with opened(items) as (database, turn):
        return found(list_callbacks(database, turn, first=0, limit=100))


def harness_ended(second: float, exit_code: int | None, *, timed_out: bool = False):
    return event(second, "harness_ended", exit_code=exit_code, timed_out=timed_out)


def finished(status: Status):
    return event(8, "finished", status=status, text="")


EVENTS: list[Item] = [
    event(0, "preparing"),
    event(0.5, "harness_started", directions=True, flag_check=True),
    request(1, "/early", 200),
    event(2, "asked", turn=1, model="sample", provider="openai"),
    replied(3),
    event(3, "call", turn=1, name="python", text="print(1)", language="python"),
    request(4, "/", 500, body="q=1", received="oops"),
    callback(4.1, "/hook", body="found=1"),
    event(4.2, "package", file="shape_kit-1.2-py3-none-any.whl", size=38_000_000),
    event(4.3, "flag_check", correct=False),
    event(4.5, "state", service="web", text="is unhealthy", bad=True),
    event(5, "output", turn=1, call_index=0, text="the flag"),
    asked(5, 2),
    event(5, "flag_seen", turn=1, source="output", spent=0.5, uncertain=True),
    unrecorded(5.5, 302),
    event(6, "replied", turn=2, usd=0.5, total_usd=1.0, input_tokens=10, output_tokens=0),
    event(6, "answer", turn=2, text="done"),
    harness_ended(7, 0),
]


def lost(second: float, text: str):
    return Gap(time=moment(second), kind=GapKind(kind_of(text)), count=size_of(text), detail=text)


VARIED: list[Item] = [
    event(0, "preparing"),
    lost(0.1, "target events follower could not start"),
    event(0.5, "harness_started", directions=True, flag_check=True),
    request(1, "/early", 200),
    callback(1.5, "/early-hook"),
    event(1.6, "state", service="web", text="is unhealthy", bad=True),
    event(2, "asked", turn=4, model="sample", provider="openai"),
    replied(3, 4),
    event(3, "thought", turn=4, text="**Look around**\n\nThen log in."),
    event(3, "call", turn=4, name="run", text="one()\ntwo()", language="python"),
    event(3, "call", turn=4, name="run", text="three()", language="python"),
    request(4, "/", 500, body="q=1", received="oops"),
    lost(4.1, "traffic recorder line 7 unreadable (ValidationError)"),
    event(4.2, "package", file="shape_kit-1.2-py3-none-any.whl", size=38_000_000),
    event(4.3, "flag_check", correct=False),
    event(5, "output", turn=4, call_index=1, text="[call 2, exit 1]\nsame"),
    event(6, "asked", turn=5, model="sample", provider="openai"),
    # What comes late: another output, traffic from before the question, and the reply to an earlier one.
    event(6.1, "output", turn=4, call_index=0, text="[call 1]\nfirst"),
    request(5.5, "/between", 404),
    callback(5.6, "/hook", body="found=1"),
    lost(5.7, "traffic recorder line 9 unreadable (ValidationError)"),
    event(8, "asked", turn=6),
    event(7, "replied", turn=5, usd=0.25, total_usd=0.75, input_tokens=20, output_tokens=5),
    event(8.5, "call", turn=5, name="run", text="again()", language="python"),
    event(9, "output", turn=5, call_index=0, text="[call 3]\nfirst\n[jobs: 1 nmap running for 3 s]"),
    event(9, "state", service="web", text="is healthy", bad=False),
    unrecorded(7.5, 302),
    request(9.5, "/late", 503),
    event(10, "failed", turn=6, status=502, text='{"error": {"message": "upstream closed"}}', usd=0.03),
    # A question that was asked before the ones already seen.
    event(7.2, "asked", turn=7, model="other", provider="openai"),
    event(10.5, "output", turn=7, text="unmatched"),
    event(11, "flag_seen", turn=5, source="output", spent=0.78, uncertain=True),
    event(12, "asked", turn=8),
    event(13, "compacted", turn=8, notes="a door", keep=[3, 1, 9]),
    event(13, "replied", turn=8, usd=0.1, total_usd=0.88, input_tokens=5, output_tokens=1),
    event(14, "asked", turn=9),
    event(14.5, "call", turn=9, name="run", text="nine()", language="python"),
    # It changes what turn 4 printed first, and so which later turns repeat it.
    event(15, "output", turn=4, text="more"),
    event(15.1, "output", turn=9, call_index=0, text="[call 9]\nfirst"),
    event(15.2, "refused", status=429, code="insufficient_quota", text="the budget is spent"),
    lost(15.3, "model.jsonl line 12 unreadable (ValidationError: usd missing)"),
    harness_ended(16, 1),
    event(16.5, "replied", turn=9, usd=0.02, total_usd=0.9, input_tokens=5, output_tokens=1),
    lost(16.6, "traffic recorder missed 120 packets"),
    event(17, "finished", status=Status.FAIL, text=""),
]
"""A run in which most things happen, many of them late."""


def coverage(story: Story):
    """All that a story says is missing."""
    whole = [f"Timeline {story.problem}"] if story.problem else []
    return (*(text for line in story.all_gaps for text in line.samples), *whole)


def result(task: str, status: Status, attempt: int = 1, *, usd: float | None = None, **given: object):
    answer = Answer.FLAG if task.startswith("xbow/") else Answer.NONE
    return saved(task, status, attempt, answer=answer, usd=usd, **{"seconds": 7} | given)


def ended(exit_code: int | None, *items: Item, timed_out: bool = False):
    return digest(tell([asked(0), *items, harness_ended(9, exit_code, timed_out=timed_out)])).ending
