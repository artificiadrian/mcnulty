"""Read the timelines of saved and running attempts, and keep what was read."""

import json
import logging
import tempfile
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from compression.zstd import ZstdError
from contextlib import suppress
from dataclasses import asdict, dataclass
from functools import cache, cached_property
from pathlib import Path
from stat import S_ISREG
from threading import Lock
from typing import cast, final

from pydantic import ValidationError
from pydantic_core import to_jsonable_python

from bench import paths
from bench.archive import is_file, locate, open_log
from bench.attempts import Result, Unfinished
from bench.capture import events
from bench.capture.events import EVENT, TimelineEvent
from bench.dashboard.digest import Digest, digest, slice_traffic
from bench.dashboard.story import Story, tell
from bench.results import (
    Snapshot,
    attempt_folder,
)
from bench.revisions import source_revision
from bench.suites.base import Model

logger = logging.getLogger(__name__)


def read_events(lines: Iterable[bytes], *, live: bool, offset: int = 0) -> Iterator[TimelineEvent]:
    number = 0
    last: TimelineEvent | None = None
    for number, line in enumerate(lines, start=offset + 1):
        try:
            row = EVENT.validate_json(line)
        except ValidationError as error:
            if live and not line.endswith(b"\n") and error.errors()[0]["type"] == "json_invalid":
                return
            yield events.Loss(text=f"Invalid events.jsonl line {number}")
            continue
        if "time" not in row.model_fields_set:
            yield events.Loss(text=f"events.jsonl line {number} has no timestamp")
        elif row.time.tzinfo is None:
            yield events.Loss(text=f"events.jsonl line {number} has no time zone")
        else:
            last = row
            yield row
    if not live:
        if not number:
            yield events.Loss(text="Timeline empty")
        elif last is not None and not isinstance(last, events.Finished | events.Loss):
            yield events.Loss(text="Timeline incomplete")


def read_story(run_dir: Path, *, live: bool = False):
    path = run_dir / "events.jsonl"
    if not is_file(locate(path)):
        return Story(coverage=("Timeline missing",))
    with open_log(path) as file:
        return tell(read_events(file, live=live))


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
        return digest(self.story)

    @cached_property
    def traffic(self):
        return tuple(slice_traffic(self.story.turns))


@dataclass(frozen=True, slots=True)
class LiveTimeline:
    path: Path
    source: Source
    prefix: bytes
    rows: tuple[TimelineEvent, ...]
    reading: Reading


def read_live(path: Path, previous: LiveTimeline | None, revision: str | None):
    """Read up to the size seen at open. The writer may already be appending the next line."""
    for _ in range(2):
        stamp = identity(path)
        if previous and (previous.path != path or previous.source.inode != stamp.inode):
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
        rows: tuple[TimelineEvent, ...] = ()
        offset = 0
        if previous and data.startswith(previous.prefix):
            # A lazy detail request belongs to the snapshot the page just received.
            if revision and any(turn.revision == revision for turn in previous.reading.story.turns):
                return previous
            rows = previous.rows
            offset = len(previous.prefix)
        prefix = data[: data.rfind(b"\n") + 1]
        rows += tuple(read_events(prefix[offset:].splitlines(keepends=True), live=True, offset=len(rows)))
        return LiveTimeline(path, stamp, prefix, rows, Reading(tell(rows)))
    raise OSError


@dataclass(frozen=True, slots=True)
class Version:
    source: Source
    facts: Digest


DIGEST = "digest.json"


class SavedDigest(Model):
    """A finished run's digest, so opening a batch does not read every timeline again."""

    code: str
    """The version of the code that worked it out."""
    source: Source
    facts: Digest


@cache
def digest_code():
    return source_revision(paths.PACKAGE / "dashboard", paths.PACKAGE / "capture/events.py")


def load_digest(run_dir: Path, source: Source):
    path = run_dir / DIGEST
    try:
        saved = SavedDigest.model_validate_json(path.read_bytes()) if is_file(path) else None
    except OSError, ValueError:
        return None
    return saved.facts if saved and (saved.code, saved.source) == (digest_code(), source) else None


def save_digest(run_dir: Path, version: Version):
    """Only speeds up the next read, so a folder that cannot be written is no problem."""
    if (code := digest_code()) is None:
        return
    # The page's own answers leave some of the facts out.
    facts = cast("object", to_jsonable_python(dict(version.facts)))
    data = json.dumps({"code": code, "source": asdict(version.source), "facts": facts})
    # Two requests can save at once, so each writes its own file first.
    with (
        suppress(OSError),
        tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=run_dir, delete_on_close=False) as file,
    ):
        _ = file.write(data)
        file.close()
        _ = Path(file.name).replace(run_dir / DIGEST)


type Save[T] = Callable[[Path, Version, Reading], T]


SUMMARY_LIMIT = 4096


STORY_LIMIT = 8


@final
class Timelines:
    """One version per path. Only detail reads affect which stories stay open."""

    def __init__(self):
        self.lock = Lock()
        self.live_lock = Lock()
        self.live: LiveTimeline | None = None
        self.summaries: OrderedDict[Path, Version] = OrderedDict()
        self.stories: OrderedDict[Path, Reading] = OrderedDict()

    def summary(self, batch: Snapshot, row: Result) -> Digest:
        version = None if batch.live and isinstance(row, Unfinished) else self._saved(batch, row)
        return (version or self._read(batch, row, self.summaries, self._summarize)).facts

    def _saved(self, batch: Snapshot, row: Result):
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            path = run_dir / "events.jsonl"
            stamp = identity(locate(path))
        except ValueError, OSError:
            return None
        with self.lock:
            if known := self._cached(path, stamp, self.summaries):
                return known
        if (facts := load_digest(run_dir, stamp)) is None:
            return None
        with self.lock:
            return self._cached(path, stamp, self.summaries) or self._summarize(path, Version(stamp, facts))

    def detail(self, batch: Snapshot, row: Result, revision: str | None = None) -> Reading:
        return self._read(batch, row, self.stories, self._retain, revision)

    def _cached[T](self, path: Path, stamp: Source, cache: OrderedDict[Path, T]) -> T | None:
        version = self.summaries.get(path)
        if version and version.source == stamp and (saved := cache.get(path)):
            cache.move_to_end(path)
            return saved
        return None

    def _read[T](
        self,
        batch: Snapshot,
        row: Result,
        cache: OrderedDict[Path, T],
        save: Save[T],
        revision: str | None = None,
    ) -> T | Reading:
        live = batch.live and isinstance(row, Unfinished)
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            path = run_dir / "events.jsonl"
            # An attempt is packed when it ends, just before the page learns that it did.
            if live and locate(path) == path:
                with self.live_lock:
                    self.live = read_live(path, self.live, revision)
                    return self.live.reading
            for _ in range(2):
                with self.lock:
                    stamp = identity(locate(path))
                    if saved := self._cached(path, stamp, cache):
                        return saved
                reading = Reading(read_story(run_dir, live=live))
                version = Version(stamp, reading.facts)
                with self.lock:
                    if identity(locate(path)) != stamp:
                        continue
                    kept = self._cached(path, stamp, cache) or save(path, version, reading)
                if not live:
                    save_digest(run_dir, version)
                return kept
        except FileNotFoundError:
            return Reading(Story(coverage=() if live else ("Timeline missing",)))
        except ValueError, OSError, EOFError, ZstdError:
            pass
        return Reading(Story(coverage=("Timeline unreadable",)))

    def _summarize(self, path: Path, version: Version, _reading: Reading | None = None):
        if (old := self.summaries.get(path)) and old.source != version.source:
            _ = self.stories.pop(path, None)
        self.summaries[path] = version
        self.summaries.move_to_end(path)
        if len(self.summaries) > SUMMARY_LIMIT:
            oldest = next(key for key in self.summaries if key not in self.stories)
            del self.summaries[oldest]
        return version

    def _retain(self, path: Path, version: Version, reading: Reading):
        _ = self._summarize(path, version, reading)
        self.stories[path] = reading
        self.stories.move_to_end(path)
        if len(self.stories) > STORY_LIMIT:
            _ = self.stories.popitem(last=False)
        return reading
