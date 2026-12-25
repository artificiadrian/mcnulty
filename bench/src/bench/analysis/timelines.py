"""Read the timelines of saved and running attempts, and keep what was read."""

import logging
import tempfile
from collections.abc import Callable, Iterable, Iterator
from compression.zstd import ZstdError
from contextlib import suppress
from dataclasses import dataclass
from functools import cached_property, lru_cache, partial
from pathlib import Path
from stat import S_ISREG
from threading import Lock
from typing import final

from pydantic import ValidationError

from bench import paths
from bench.analysis.digest import RunFacts, run_facts, slice_traffic
from bench.analysis.story import Gap, Story, tell
from bench.capture import events
from bench.capture.events import EVENT, TimelineEvent
from bench.records import Record
from bench.revisions import source_revision
from bench.saved.archive import is_file, locate, open_log, packed
from bench.saved.attempts import Result, Unfinished
from bench.saved.batches import Snapshot, attempt_folder

logger = logging.getLogger(__name__)


def read_events(lines: Iterable[bytes], *, live: bool, offset: int = 0) -> Iterator[TimelineEvent | Gap]:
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
            yield Gap("Timeline empty")
        elif last is not None and not isinstance(last, events.Finished | events.Loss):
            yield Gap("Timeline incomplete")


def read_story(run_dir: Path):
    path = run_dir / "events.jsonl"
    if not is_file(locate(path)):
        return Story(coverage=("Timeline missing",))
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
    rows: tuple[TimelineEvent | Gap, ...]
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
        rows: tuple[TimelineEvent | Gap, ...] = ()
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


class SavedDigest(Record):
    """A finished run's facts, so opening a batch does not read every timeline again."""

    code: str
    """The fingerprint of the code that worked them out."""
    source: Source
    facts: RunFacts


def digest_code():
    """Read this at the start. Later the files may differ from the code that runs."""
    return source_revision(paths.PACKAGE / "analysis", paths.PACKAGE / "capture/events.py")


def load_digest(code: str, timeline: SavedTimeline):
    path = timeline.run_dir / DIGEST
    try:
        saved = SavedDigest.model_validate_json(path.read_bytes()) if is_file(path) else None
    except OSError, ValueError:
        return None
    return saved.facts if saved and (saved.code, saved.source) == (code, timeline.source) else None


def save_digest(code: str, timeline: SavedTimeline, facts: RunFacts):
    """Only speeds up the next read, so a folder that cannot be written is no problem."""
    data = SavedDigest(code=code, source=timeline.source, facts=facts).model_dump_json()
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


def read_saved(code: str, timeline: SavedTimeline):
    reading = Reading(read_story(timeline.run_dir))
    if current(timeline.run_dir) != timeline:
        raise ChangedError
    save_digest(code, timeline, reading.facts)
    return reading


def read_facts(code: str, timeline: SavedTimeline):
    return load_digest(code, timeline) or read_saved(code, timeline).facts


def steady[T](run_dir: Path, read: Callable[[SavedTimeline], T]) -> T:
    """Read again once if the file changed meanwhile, as when an attempt that just ended is packed."""
    try:
        return read(current(run_dir))
    except ChangedError:
        return read(current(run_dir))


STORIES = 8
LIVE_STORIES = 4
UNREADABLE = (ValueError, OSError, EOFError, ZstdError)


def unread(error: Exception, *, live: bool):
    if isinstance(error, FileNotFoundError):
        return Reading(Story(coverage=() if live else ("Timeline missing",)))
    return Reading(Story(coverage=("Timeline unreadable",)))


def is_live(batch: Snapshot, row: Result):
    return batch.live and isinstance(row, Unfinished)


def growing(run_dir: Path):
    """An attempt is packed when it ends, just before the page learns that it did."""
    return not is_file(packed(run_dir / "events.jsonl"))


@final
class Timelines:
    """Only detail reads keep a whole story."""

    def __init__(self, code: str):
        """`code` is the `digest_code` of the code that runs."""
        self.facts = partial(read_facts, code)
        self.saved = lru_cache(STORIES)(partial(read_saved, code))
        self.live_lock = Lock()
        self.live: dict[Path, LiveTimeline] = {}
        """The live timelines read last, the newest at the end. Batches can run side by side."""

    def summary(self, batch: Snapshot, row: Result) -> RunFacts:
        live = is_live(batch, row)
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            if live and growing(run_dir):
                return self._follow(run_dir).facts
            return steady(run_dir, self.facts)
        except UNREADABLE as error:
            return unread(error, live=live).facts

    def detail(self, batch: Snapshot, row: Result, revision: str | None = None) -> Reading:
        live = is_live(batch, row)
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            if live and growing(run_dir):
                return self._follow(run_dir, revision)
            return steady(run_dir, self.saved)
        except UNREADABLE as error:
            return unread(error, live=live)

    def _follow(self, run_dir: Path, revision: str | None = None):
        path = run_dir / "events.jsonl"
        with self.live_lock:
            live = read_live(path, self.live.pop(path, None), revision)
            self.live[path] = live
            if len(self.live) > LIVE_STORIES:
                del self.live[next(iter(self.live))]
            return live.reading
