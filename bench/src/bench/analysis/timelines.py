"""Read the timelines of saved and running attempts, and keep what was read."""

import logging
import secrets
import sqlite3
import tempfile
from collections import OrderedDict
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from functools import cached_property, lru_cache, partial
from itertools import starmap
from pathlib import Path
from stat import S_ISREG
from threading import Lock
from time import monotonic
from typing import final

from bench.analysis.backlog import Backlog, Work
from bench.analysis.database import Database, locate, open_timeline
from bench.analysis.digest import RunFacts, run_facts
from bench.analysis.gaps import Problem
from bench.analysis.story import Story, Telling, Turn
from bench.analysis.traffic import TrafficSlice
from bench.capture.layout import FINISHED, LIVE
from bench.records import Record
from bench.saved.archive import is_file
from bench.saved.attempts import Result, Unfinished
from bench.saved.batches import Snapshot, attempt_folder

logger = logging.getLogger(__name__)


def read_story(run_dir: Path, *, live: bool = False):
    """The story of a run, read from the start of its timeline."""
    telling = Telling()
    with open_timeline(run_dir) as database:
        telling.advance(database)
    return telling.story(live=live)


@dataclass(frozen=True, slots=True)
class Stamp:
    """One file at one moment."""

    inode: int
    size: int
    modified: int
    changed: int


@dataclass(frozen=True, slots=True)
class Source:
    """What a timeline is read from."""

    file: Stamp
    added: Stamp | None
    """SQLite's write-ahead log, which holds the newest rows of a timeline that Bench did not finish."""

    @property
    def size(self):
        return self.file.size + (self.added.size if self.added else 0)


def stamp(path: Path):
    stat = path.lstat()
    if not S_ISREG(stat.st_mode):
        raise FileNotFoundError(path)
    return Stamp(stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def identity(run_dir: Path):
    path = locate(run_dir)
    added = None
    if path.name == LIVE:
        with suppress(FileNotFoundError):
            added = stamp(path.with_name(f"{LIVE}-wal"))
    return Source(stamp(path), added)


@dataclass(frozen=True, slots=True)
class Marks:
    """When each part of a live run last changed, as the newest row that was read then."""

    name: str
    """Differs from that of every other reading of the run, also after a restart."""
    last: int
    turns: tuple[int, ...] = ()
    traffic: tuple[int, ...] = ()

    @property
    def version(self):
        return f"{self.name}-{self.last}"


@dataclass(frozen=True, slots=True)
class News:
    """What a page gets that has an earlier version of a run, or none."""

    whole: bool
    """False when it holds only what changed. Everything else is as the page has it."""
    turns: tuple[Turn, ...]
    traffic: tuple[TrafficSlice, ...]


@dataclass(frozen=True)
class Reading:
    """A story with what the page derives from it, worked out when first needed."""

    story: Story
    marks: Marks | None = None
    """None for a run that has ended, whose page asks only once."""

    @cached_property
    def facts(self):
        return run_facts(self.story)

    def since(self, version: str | None):
        """What changed since a version that `Marks` named. All of it when that is not known here."""
        story, marks = self.story, self.marks
        name, _, last = (version or "").rpartition("-")
        if marks is None or name != marks.name or not last.isdecimal():
            return News(whole=True, turns=story.turns, traffic=story.traffic)
        seen = int(last)
        return News(
            whole=False,
            turns=tuple(turn for turn, mark in zip(story.turns, marks.turns, strict=True) if mark > seen),
            traffic=tuple(
                part for part, mark in zip(story.traffic, marks.traffic, strict=True) if mark > seen
            ),
        )


def compare[T: Turn | TrafficSlice](
    parts: tuple[T, ...], before: tuple[T, ...], marks: tuple[int, ...], last: int
):
    """The mark of each part: the one it had, or `last` for a part that is new or changed."""
    known = {key_of(part): (part, mark) for part, mark in zip(before, marks, strict=True)}
    return tuple(
        found[1] if (found := known.get(key_of(part))) and found[0] == part else last for part in parts
    )


def key_of(part: Turn | TrafficSlice):
    return part.facts.number if isinstance(part, Turn) else part.time


@final
class Following:
    """A live run's timeline, read further with every look at it."""

    def __init__(self, inode: int):
        self.inode = inode
        self.telling = Telling()
        self.reading: Reading | None = None
        self.step = 0

    def advance(self, database: Database):
        self.telling.advance(database)
        former, last = self.reading, self.telling.last
        if former and former.marks and former.marks.last == last:
            return former
        story = self.telling.story(live=True)
        if former and former.marks and self.telling.slices.step == self.step:
            marks = Marks(
                former.marks.name,
                last,
                compare(story.turns, former.story.turns, former.marks.turns, last),
                compare(story.traffic, former.story.traffic, former.marks.traffic, last),
            )
        else:
            # Longer slices replace the ones that the page has.
            self.step = self.telling.slices.step
            marks = Marks(
                secrets.token_hex(8), last, (last,) * len(story.turns), (last,) * len(story.traffic)
            )
        self.reading = Reading(story, marks)
        return self.reading


@dataclass(frozen=True, slots=True)
class SavedTimeline:
    """An attempt's saved timeline, as its file was at one moment. A changed file is another one."""

    run_dir: Path
    source: Source


def current(run_dir: Path):
    return SavedTimeline(run_dir, identity(run_dir))


DIGEST = "digest.json"
FACTS_VERSION = 3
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
    """Read again once if the file changed meanwhile, as when an attempt just ended."""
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
UNREADABLE = (ValueError, OSError, sqlite3.Error)


def is_live(batch: Snapshot, row: Result):
    return batch.live and isinstance(row, Unfinished)


def growing(run_dir: Path):
    """An attempt's timeline is finished when it ends, just before the page learns that it did."""
    return not is_file(run_dir / FINISHED)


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
        self.live: dict[Path, Following] = {}
        """The live timelines read last, the newest at the end. Batches can run side by side."""
        self.backlog = Backlog()
        self.reported: set[tuple[Path, str]] = set()
        """The problems in the log. The page asks for the same run every few seconds."""

    def _unread(self, run_dir: Path, error: Exception, *, live: bool):
        if isinstance(error, FileNotFoundError):
            return Reading(Story(problem=None if live else Problem.MISSING))
        if (problem := (run_dir, str(error))) not in self.reported:
            self.reported.add(problem)
            logger.warning("Cannot read the timeline in %s: %s", run_dir, error)
        return Reading(Story(problem=Problem.UNREADABLE))

    def summary(self, batch: Snapshot, row: Result) -> RunFacts:
        """The facts of a run, however long it takes to read them."""
        live = is_live(batch, row)
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            if live and growing(run_dir):
                return self._follow(run_dir).facts
            return steady(run_dir, self._facts)
        except UNREADABLE as error:
            return self._unread(batch.folder / row.planned.id, error, live=live).facts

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
                return Behind(run_dir, identity(run_dir).size, partial(self._catch_up, run_dir))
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
                _ = identity(run_dir)
                followed = self.live.get(run_dir)
                return followed.reading.facts if followed and followed.reading else None
            return self._recall(current(run_dir))
        except UNREADABLE as error:
            return self._unread(batch.folder / row.planned.id, error, live=live).facts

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
            self._keep(timeline, self._unread(timeline.run_dir, error, live=False).facts)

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

    def detail(self, batch: Snapshot, row: Result) -> Reading:
        live = is_live(batch, row)
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            if live and growing(run_dir):
                return self._follow(run_dir)
            reading = steady(run_dir, self.saved)
            self._keep(current(run_dir), reading.facts)
        except UNREADABLE as error:
            return self._unread(batch.folder / row.planned.id, error, live=live)
        return reading

    def _follow(self, run_dir: Path):
        with self.live_lock, open_timeline(run_dir) as database:
            inode = stamp(locate(run_dir)).inode
            # It stays in its place meanwhile, for the pages that take what is there.
            followed = self.live.get(run_dir)
            if followed is None or followed.inode != inode:
                followed = Following(inode)
            try:
                reading = followed.advance(database)
            except BaseException:
                # It may have taken in some of the rows, so the next look starts again.
                _ = self.live.pop(run_dir, None)
                raise
            _ = self.live.pop(run_dir, None)
            self.live[run_dir] = followed
            if len(self.live) > LIVE_STORIES:
                del self.live[next(iter(self.live))]
            return reading
