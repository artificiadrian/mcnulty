"""Read the timelines of saved and running attempts, and keep what was read."""

import logging
import tempfile
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from compression.zstd import ZstdError
from contextlib import suppress
from dataclasses import dataclass
from functools import cached_property, lru_cache, partial
from itertools import starmap
from pathlib import Path
from stat import S_ISREG
from threading import Lock
from time import monotonic
from typing import final

from pydantic import ValidationError

from bench.analysis.backlog import Backlog, Work
from bench.analysis.digest import RunFacts, run_facts, slice_traffic
from bench.analysis.gaps import Problem
from bench.analysis.story import Gap, Story, tell
from bench.capture import events
from bench.capture.events import EVENT, TimelineEvent
from bench.records import Record
from bench.saved.archive import is_file, locate, open_log, packed
from bench.saved.attempts import Result, Unfinished
from bench.saved.batches import Snapshot, attempt_folder

logger = logging.getLogger(__name__)


def read_events(
    lines: Iterable[bytes], *, live: bool, offset: int = 0
) -> Iterator[TimelineEvent | Gap | Problem]:
    number = 0
    last: TimelineEvent | None = None
    for number, line in enumerate(lines, start=offset + 1):
        try:
            last = EVENT.validate_json(line)
        except ValidationError as error:
            if live and not line.endswith(b"\n") and error.errors()[0]["type"] == "json_invalid":
                return
            yield Gap(f"Invalid events.jsonl line {number}")
        else:
            yield last
    if not live:
        if not number:
            yield Problem.EMPTY
        elif last is not None and not isinstance(last, events.Finished | events.Loss):
            yield Problem.INCOMPLETE


def read_story(run_dir: Path):
    path = run_dir / "events.jsonl"
    if not is_file(locate(path)):
        return Story(problem=Problem.MISSING)
    with open_log(path) as file:
        return tell(read_events(file, live=False))


@dataclass(frozen=True, slots=True)
class Source:
    inode: int
    size: int
    modified: int
    changed: int


def identity(path: Path) -> Source:
    stat = path.lstat()
    if not S_ISREG(stat.st_mode):
        raise FileNotFoundError(path)
    return Source(stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@dataclass(frozen=True)
class Reading:
    """A story with what the page derives from it, worked out when first needed."""

    story: Story

    @cached_property
    def facts(self):
        return run_facts(self.story)

    @cached_property
    def traffic(self):
        return tuple(slice_traffic(self.story.turns))


@dataclass(frozen=True, slots=True)
class LiveTimeline:
    source: Source
    prefix: bytes
    rows: tuple[TimelineEvent | Gap | Problem, ...]
    reading: Reading


def read_live(path: Path, previous: LiveTimeline | None, revision: str | None):
    """Read up to the size seen at open. The writer may already be appending the next line."""
    for _ in range(2):
        stamp = identity(path)
        if previous and previous.source.inode != stamp.inode:
            previous = None
        if previous and previous.source == stamp:
            return previous
        with path.open("rb") as file:
            data = file.read(stamp.size)
        after = identity(path)
        if len(data) != stamp.size or (
            after != stamp and (after.inode != stamp.inode or after.size <= stamp.size)
        ):
            continue
        rows: tuple[TimelineEvent | Gap | Problem, ...] = ()
        offset = 0
        if previous and data.startswith(previous.prefix):
            # A lazy detail request belongs to the snapshot the page just received.
            if revision and any(turn.revision == revision for turn in previous.reading.story.turns):
                return previous
            rows = previous.rows
            offset = len(previous.prefix)
        prefix = data[: data.rfind(b"\n") + 1]
        rows += tuple(read_events(prefix[offset:].splitlines(keepends=True), live=True, offset=len(rows)))
        return LiveTimeline(stamp, prefix, rows, Reading(tell(rows)))
    raise OSError


@dataclass(frozen=True, slots=True)
class SavedTimeline:
    """An attempt's saved timeline, as its file was at one moment. A changed file is another one."""

    run_dir: Path
    source: Source


def current(run_dir: Path):
    return SavedTimeline(run_dir, identity(locate(run_dir / "events.jsonl")))


DIGEST = "digest.json"
FACTS_VERSION = 2
"""Raise it when the same timeline gives other facts than before. Bench then works out the facts of saved runs
again. Other changes to this code leave them alone, because reading every timeline again takes minutes."""


class SavedDigest(Record):
    """A finished run's facts, so opening a batch does not read every timeline again."""

    version: int
    """The `FACTS_VERSION` of the code that worked them out."""
    source: Source
    facts: RunFacts


def load_digest(timeline: SavedTimeline):
    path = timeline.run_dir / DIGEST
    try:
        saved = SavedDigest.model_validate_json(path.read_bytes()) if is_file(path) else None
    except OSError, ValueError:
        return None
    return (
        saved.facts if saved and (saved.version, saved.source) == (FACTS_VERSION, timeline.source) else None
    )


def save_digest(timeline: SavedTimeline, facts: RunFacts):
    """Only speeds up the next read, so a folder that cannot be written is no problem."""
    data = SavedDigest(version=FACTS_VERSION, source=timeline.source, facts=facts).model_dump_json()
    # Two requests can save at once, so each writes its own file first.
    with (
        suppress(OSError),
        tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=timeline.run_dir, delete_on_close=False
        ) as file,
    ):
        _ = file.write(data)
        file.close()
        _ = Path(file.name).replace(timeline.run_dir / DIGEST)


class ChangedError(OSError):
    """The timeline's file changed while it was read."""


def read_saved(timeline: SavedTimeline):
    reading = Reading(read_story(timeline.run_dir))
    if current(timeline.run_dir) != timeline:
        raise ChangedError
    save_digest(timeline, reading.facts)
    return reading


def steady[T](run_dir: Path, read: Callable[[SavedTimeline], T]) -> T:
    """Read again once if the file changed meanwhile, as when an attempt that just ended is packed."""
    try:
        return read(current(run_dir))
    except ChangedError:
        return read(current(run_dir))


def save_facts(run_dir: Path):
    """Work out a finished run's facts now, so that no page has to."""
    try:
        _ = steady(run_dir, read_saved)
    except Exception:
        # Without them a page reads the timeline itself, so nothing here may stop a batch.
        logger.exception("%s: the dashboard's facts could not be saved", run_dir.name)


STORIES = 8
KNOWN = 4000
LIVE_STORIES = 4
UNREADABLE = (ValueError, OSError, EOFError, ZstdError)


def unread(error: Exception, *, live: bool):
    if isinstance(error, FileNotFoundError):
        return Reading(Story(problem=None if live else Problem.MISSING))
    return Reading(Story(problem=Problem.UNREADABLE))


def is_live(batch: Snapshot, row: Result):
    return batch.live and isinstance(row, Unfinished)


def growing(run_dir: Path):
    """An attempt is packed when it ends, just before the page learns that it did."""
    return not is_file(packed(run_dir / "events.jsonl"))


@dataclass(frozen=True, slots=True)
class Behind:
    """A run whose facts lag behind its timeline."""

    run_dir: Path
    size: int
    work: Work


type Attempt = tuple[Snapshot, Result]


@final
class Timelines:
    """Only detail reads keep a whole story."""

    def __init__(self):
        self.saved = lru_cache(STORIES)(read_saved)
        self.known: OrderedDict[SavedTimeline, RunFacts] = OrderedDict()
        """The facts of finished runs, the ones used last at the end."""
        self.known_lock = Lock()
        self.live_lock = Lock()
        self.live: dict[Path, LiveTimeline] = {}
        """The live timelines read last, the newest at the end. Batches can run side by side."""
        self.backlog = Backlog()

    def summary(self, batch: Snapshot, row: Result) -> RunFacts:
        """The facts of a run, however long it takes to read them."""
        live = is_live(batch, row)
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            if live and growing(run_dir):
                return self._follow(run_dir).facts
            return steady(run_dir, self._facts)
        except UNREADABLE as error:
            return unread(error, live=live).facts

    def gather(self, attempts: Iterable[Attempt], patience: float) -> tuple[RunFacts | None, ...]:
        """The facts of many runs, after at most `patience` seconds. None for a run whose timeline is still
        read in the background."""
        attempts = tuple(attempts)
        deadline = monotonic() + patience
        behind = sorted(filter(None, starmap(self._behind, attempts)), key=lambda job: job.size, reverse=True)
        # The smallest is asked for last and so goes first. Most runs then show up at once.
        for done in [self.backlog.ask(job.run_dir, job.work) for job in behind]:
            _ = done.wait(max(0, deadline - monotonic()))
        return tuple(starmap(self.ready, attempts))

    def _behind(self, batch: Snapshot, row: Result):
        """What must be read before the facts of a run are complete."""
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            if is_live(batch, row) and growing(run_dir):
                size = identity(run_dir / "events.jsonl").size
                return Behind(run_dir, size, partial(self._catch_up, run_dir))
            timeline = current(run_dir)
        except UNREADABLE:
            return None
        if self._recall(timeline):
            return None
        return Behind(run_dir, timeline.source.size, partial(self._learn, timeline))

    def ready(self, batch: Snapshot, row: Result) -> RunFacts | None:
        """The facts of a run as far as they are known without reading its timeline."""
        live = is_live(batch, row)
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            if live and growing(run_dir):
                path = run_dir / "events.jsonl"
                _ = identity(path)
                followed = self.live.get(path)
                return followed.reading.facts if followed else None
            return self._recall(current(run_dir))
        except UNREADABLE as error:
            return unread(error, live=live).facts

    def _catch_up(self, run_dir: Path):
        with suppress(*UNREADABLE):
            _ = self._follow(run_dir).facts

    def _learn(self, timeline: SavedTimeline):
        try:
            _ = self._facts(timeline)
        except ChangedError:
            # The next request sees another file.
            return
        except UNREADABLE as error:
            self._keep(timeline, unread(error, live=False).facts)

    def _recall(self, timeline: SavedTimeline):
        if facts := self.known.get(timeline) or load_digest(timeline):
            self._keep(timeline, facts)
        return facts

    def _keep(self, timeline: SavedTimeline, facts: RunFacts):
        with self.known_lock:
            self.known[timeline] = facts
            self.known.move_to_end(timeline)
            if len(self.known) > KNOWN:
                _ = self.known.popitem(last=False)

    def _facts(self, timeline: SavedTimeline):
        facts = self._recall(timeline) or read_saved(timeline).facts
        self._keep(timeline, facts)
        return facts

    def detail(self, batch: Snapshot, row: Result, revision: str | None = None) -> Reading:
        live = is_live(batch, row)
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            if live and growing(run_dir):
                return self._follow(run_dir, revision)
            reading = steady(run_dir, self.saved)
            self._keep(current(run_dir), reading.facts)
        except UNREADABLE as error:
            return unread(error, live=live)
        return reading

    def _follow(self, run_dir: Path, revision: str | None = None):
        path = run_dir / "events.jsonl"
        with self.live_lock:
            # It stays in its place meanwhile, for the pages that take what is there.
            live = read_live(path, self.live.get(path), revision)
            _ = self.live.pop(path, None)
            self.live[path] = live
            if len(self.live) > LIVE_STORIES:
                del self.live[next(iter(self.live))]
            return live.reading
