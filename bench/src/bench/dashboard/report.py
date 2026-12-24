"""What the dashboard shows: saved batches, and each run's timeline grouped into the agent's turns."""

import json
import logging
import tempfile
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Iterator
from compression.zstd import ZstdError
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from stat import S_ISREG
from threading import Lock
from typing import Literal, cast, final

from pydantic import TypeAdapter, ValidationError, computed_field
from pydantic_core import to_jsonable_python

from bench import paths
from bench.archive import is_file, locate, open_log
from bench.attempts import Result, StopReason, Unfinished, charges_of, evidence_of, save_result
from bench.capture import events
from bench.capture.events import EVENT, TimelineEvent
from bench.comparison import (
    Attempt,
    Average,
    Comparison,
    Pair,
    RunningSide,
    baseline_attempts,
    costs,
    paired,
    spending_changes,
    suite_changes,
    suite_means,
    task_means,
)
from bench.dashboard.answer import SavedAnswer, saved_answer
from bench.dashboard.story import Digest, Story, TrafficSlice, TurnRow, describe_turn, tell
from bench.delivery import Spending, delivery, over_budget, spending
from bench.frozen import frozen
from bench.proxy.records import ProxyDiagnostics
from bench.results import (
    BATCH_NAME,
    Batch,
    Score,
    Scores,
    Snapshot,
    TaskScore,
    attempt_folder,
    scored,
    scores,
    snapshot,
)
from bench.revisions import source_revision
from bench.suites.base import Answer, MatchSource, Model, Status

# The page's statuses: Bench's own, and these two for what is unfinished in a live batch.
type Shown = Status | Literal["running", "waiting"]

SETTINGS = TypeAdapter(Batch)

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


@dataclass(frozen=True, slots=True)
class LiveTimeline:
    path: Path
    source: Source
    prefix: bytes
    rows: tuple[TimelineEvent, ...]
    story: Story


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
            if revision and any(turn.revision == revision for turn in previous.story.turns):
                return previous
            rows = previous.rows
            offset = len(previous.prefix)
        prefix = data[: data.rfind(b"\n") + 1]
        rows += tuple(read_events(prefix[offset:].splitlines(keepends=True), live=True, offset=len(rows)))
        return LiveTimeline(path, stamp, prefix, rows, tell(rows))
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


type Save[T] = Callable[[Path, Version, Story], T]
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
        self.stories: OrderedDict[Path, Story] = OrderedDict()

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

    def detail(self, batch: Snapshot, row: Result, revision: str | None = None) -> Story:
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
    ) -> T | Story:
        live = batch.live and isinstance(row, Unfinished)
        try:
            run_dir = attempt_folder(batch.folder, row.planned)
            path = run_dir / "events.jsonl"
            # An attempt is packed when it ends, just before the page learns that it did.
            if live and locate(path) == path:
                with self.live_lock:
                    self.live = read_live(path, self.live, revision)
                    return self.live.story
            for _ in range(2):
                with self.lock:
                    stamp = identity(locate(path))
                    if saved := self._cached(path, stamp, cache):
                        return saved
                story = read_story(run_dir, live=live)
                version = Version(stamp, story.facts)
                with self.lock:
                    if identity(locate(path)) != stamp:
                        continue
                    kept = self._cached(path, stamp, cache) or save(path, version, story)
                if not live:
                    save_digest(run_dir, version)
                return kept
        except FileNotFoundError:
            return Story(coverage=() if live else ("Timeline missing",))
        except ValueError, OSError, EOFError, ZstdError:
            return Story(coverage=("Timeline unreadable",))
        return Story(coverage=("Timeline unreadable",))

    def _summarize(self, path: Path, version: Version, _story: Story | None = None):
        if (old := self.summaries.get(path)) and old.source != version.source:
            _ = self.stories.pop(path, None)
        self.summaries[path] = version
        self.summaries.move_to_end(path)
        if len(self.summaries) > SUMMARY_LIMIT:
            oldest = next(key for key in self.summaries if key not in self.stories)
            del self.summaries[oldest]
        return version

    def _retain(self, path: Path, version: Version, story: Story):
        _ = self._summarize(path, version, story)
        self.stories[path] = story
        self.stories.move_to_end(path)
        if len(self.stories) > STORY_LIMIT:
            _ = self.stories.popitem(last=False)
        return story


class RunRow(Model):
    facts: Digest
    task: str
    attempt: int
    status: Shown
    reason: str
    detail: str
    seconds: float
    usd: float | None
    lost_usd: float
    grade: Status | None
    submitted: bool | None
    answer_present: bool | None
    has_flag: bool
    timed_out: bool
    over_budget: bool | None
    proxy: ProxyDiagnostics | None


def describe_run(result: Result, facts: Digest, *, live: bool, settings: Batch | None = None):
    saved = save_result(result)
    if saved.coverage:
        facts = facts.model_copy(update={"coverage": facts.coverage + saved.coverage})
    status: Shown = saved.status
    if status == Status.INCOMPLETE and live:
        # One run at a time has started without a saved result.
        status = "running" if facts.started else "waiting"
    counted = status == "running" and not facts.coverage and not facts.uncertain
    unfinished = status in ("running", "waiting")
    return RunRow(
        facts=facts,
        task=saved.task,
        attempt=saved.attempt,
        status=status,
        reason="" if unfinished else saved.reason,
        detail="" if unfinished else saved.detail,
        seconds=saved.seconds,
        usd=facts.spent if counted else saved.usd,
        lost_usd=facts.lost if counted or saved.usd is None else saved.lost_usd,
        grade=saved.grade,
        submitted=saved.submitted,
        answer_present=saved.answer_present,
        has_flag=saved.answer is Answer.FLAG,
        timed_out=saved.timed_out,
        proxy=saved.proxy,
        over_budget=over_budget(charges_of(result), settings),
    )


def read_summary(folder: Path):
    try:
        return snapshot(folder)
    except OSError:
        return None
    except ValueError:
        logger.warning("%s has a summary.json the dashboard cannot read", folder.name)
        return None


def read_settings(folder: Path):
    try:
        path = folder / "batch.json"
        return None if path.is_symlink() else SETTINGS.validate_json(path.read_bytes())
    except OSError, ValidationError:
        return None


def comparable(run: RunRow):
    """Whether a scored run's cost and turns are both known."""
    known = run.usd is not None and run.facts.started and not run.facts.coverage
    return scored(run.status) and known


def turn_counts(runs: Iterable[RunRow]):
    return task_means(
        (row.task, row.status == Status.PASS, row.facts.turns) for row in runs if comparable(row)
    )


def identities(ids: set[str | None]):
    known = sorted(image for image in ids if image)
    if not known:
        return "unknown"
    label = "mixed " if len(known) > 1 else ""
    return label + ", ".join(known) + (", unknown" if None in ids else "")


def settings_changes(baseline: Batch | None, current: Batch | None):
    """Report differences and gaps without printing arbitrary harness arguments."""
    if baseline is None or current is None:
        old = "unknown" if baseline is None else "recorded"
        new = "unknown" if current is None else "recorded"
        yield f"Settings {old} → {new}"
        return
    for label, left, right in (
        ("Budget in cents", baseline.cents, current.cents),
        ("Timeout in seconds", baseline.timeout, current.timeout),
        ("Repeats", baseline.repeat, current.repeat),
        ("Image tag", baseline.image, current.image),
    ):
        if left != right:
            yield f"{label} {left} → {right}"
    for label, old_revision, new_revision in (
        ("Runner source", baseline.runner_revision, current.runner_revision),
        ("Pricing catalog", baseline.pricing_revision, current.pricing_revision),
    ):
        if old_revision is None or new_revision is None:
            old = "recorded" if old_revision else "unknown"
            new = "recorded" if new_revision else "unknown"
            yield f"{label} {old} → {new}"
        elif old_revision != new_revision:
            yield f"{label} differs"
    if baseline.runtime != current.runtime or baseline.runtime is None:
        old = "unknown" if baseline.runtime is None else baseline.runtime or "Docker default"
        new = "unknown" if current.runtime is None else current.runtime or "Docker default"
        yield f"Runtime {old} → {new}"
    if baseline.args != current.args:
        yield "Harness arguments differ"
    previous = {row.suite: row.commit for row in baseline.revisions}
    latest = {row.suite: row.commit for row in current.revisions}
    for suite in sorted(previous.keys() | latest.keys()):
        a, b = previous.get(suite), latest.get(suite)
        if a != b or a is None:
            yield f"{suite} commit {a or 'unknown'} → {b or 'unknown'}"


def builds(batch: Snapshot):
    return {
        row.planned.image
        for row in batch.rows
        if row.planned.image is not None or not isinstance(row, Unfinished)
    }


def conditions(
    before: Snapshot, after: Snapshot, previous: Batch | None, current: Batch | None
) -> Iterator[str]:
    yield from settings_changes(previous, current)
    old = builds(before)
    new = builds(after)
    if old != new or len(old) != 1 or None in old:
        yield f"Image IDs {identities(old)} → {identities(new)}"


def running_side(before: Snapshot, batch: Snapshot) -> RunningSide | None:
    if before.live:
        return "Both batches" if batch.live else "Baseline"
    return "Batch" if batch.live else None


def observed_models(runs: list[RunRow], shared: set[str]):
    return {
        model
        for row in runs
        if row.task in shared and scored(row.status)
        for model in row.facts.models or (None,)
    }


def model_notes(scores: Scores, sample: Pair | None, old: list[RunRow], runs: list[RunRow], shared: set[str]):
    tasks = sum(row.shared for row in scores.differences)
    if not sample:
        if tasks:
            yield f"Model comparison covers 0/{tasks} paired tasks"
        return
    left_runs = sum(row.before_runs for row in scores.differences)
    right_runs = sum(row.after_runs for row in scores.differences)
    if sample.before.runs < left_runs or sample.after.runs < right_runs:
        yield (
            f"Model comparison covers {sample.shared}/{tasks} paired tasks, "
            f"{sample.before.runs}/{left_runs} → {sample.after.runs}/{right_runs} scored runs"
        )
    # A partial timeline can still identify a model, even when its turn count is unusable.
    left = observed_models(old, shared)
    right = observed_models(runs, shared)
    if left != right or len(left) != 1 or None in left:
        yield f"Observed models on paired tasks {identities(left)} → {identities(right)}"


class BatchRow(Model):
    name: str
    live: bool
    settings: Batch | None
    scores: tuple[Score, ...]


class BatchSummary(Model):
    batch: BatchRow
    counts: frozendict[Status, int]
    spending: Spending
    seconds: float

    @computed_field
    @property
    def stopped(self) -> bool:
        return not self.batch.live and any(
            self.counts.get(status) for status in (Status.INCOMPLETE, Status.CANCELLED)
        )


class BatchDetail(Model):
    batch: BatchRow
    tasks: frozendict[str, TaskScore]
    cost: frozendict[str, Average]
    turns: frozendict[str, Average]
    runs: tuple[RunRow, ...]
    comparison: Comparison | None


class RunDetail(Model):
    run: RunRow
    saved_answer: SavedAnswer
    match_source: MatchSource | None
    stop_reason: StopReason | None
    image: str | None
    models: tuple[str, ...]
    harness_started: datetime | None
    harness_ended: datetime | None
    exit_code: int | None
    timeline: tuple[TurnRow, ...]
    traffic: tuple[TrafficSlice, ...]
    attempts: tuple[Attempt, ...]


@dataclass(frozen=True, slots=True)
class SavedRun:
    batch: Snapshot
    result: Result
    story: Story


@final
class Library:
    """Only dated batch folders and the attempts listed in their summaries are accessible."""

    def __init__(self, root: Path):
        self.root = root
        self.timelines = Timelines()

    def find(self, name: str):
        folder = self.root / name
        if not BATCH_NAME.fullmatch(name) or folder.is_symlink() or (folder / "summary.json").is_symlink():
            return None
        return read_summary(folder)

    def batches(self):
        names = sorted((path.name for path in self.root.glob("*")), reverse=True)
        for name in names:
            if batch := self.find(name):
                yield BatchSummary(
                    batch=BatchRow(
                        name=name,
                        live=batch.live,
                        settings=read_settings(batch.folder),
                        scores=scores(batch.rows).suites,
                    ),
                    counts=frozen(Counter(row.status for row in batch.rows)),
                    spending=spending(batch.rows),
                    seconds=sum(evidence.seconds for row in batch.rows if (evidence := evidence_of(row))),
                )

    def batch(self, name: str, against: str | None):
        if not (batch := self.find(name)):
            return None
        before = self.find(against) if against else None
        return self.describe(batch, before)

    def describe(self, batch: Snapshot, before: Snapshot | None):
        scoring = scores(batch.rows, before.rows if before else None)
        settings = read_settings(batch.folder)
        runs = [self.row(batch, row, settings) for row in batch.rows]
        cost = costs(batch.rows)
        turns = turn_counts(runs)
        comparison = None
        if before:
            baseline = read_settings(before.folder)
            old = [
                self.row(before, row, baseline)
                for row in before.rows
                if row.planned.task in turns and scored(row.status) and charges_of(row)
            ]
            previous = turn_counts(old)
            old_cost = costs(before.rows)
            notes = list(conditions(before, batch, baseline, settings))
            shared = previous.keys() & turns.keys()
            sample = paired(previous, turns)
            notes.extend(model_notes(scoring, sample, old, runs, shared))
            comparison = Comparison(
                running=running_side(before, batch),
                baseline=baseline_attempts(before.rows, scoring),
                suites=suite_changes(
                    scoring, before.rows, batch.rows, cost=(old_cost, cost), turns=(previous, turns)
                ),
                cost=paired(old_cost, cost),
                turns=sample,
                spending=spending_changes(before.rows, batch.rows),
                delivery=delivery(before, batch, baseline, settings),
                exclusions=scoring.exclusions,
                conditions=tuple(notes),
            )
        return BatchDetail(
            batch=BatchRow(name=batch.folder.name, live=batch.live, settings=settings, scores=scoring.suites),
            tasks=scoring.tasks,
            cost=frozen(suite_means(cost)),
            turns=frozen(suite_means(turns)),
            runs=tuple(runs),
            comparison=comparison,
        )

    def row(self, batch: Snapshot, row: Result, settings: Batch | None):
        return describe_run(row, self.timelines.summary(batch, row), live=batch.live, settings=settings)

    def attempt(self, name: str, task: str, attempt: int, revision: str | None = None):
        if not (batch := self.find(name)):
            return None
        for result in batch.rows:
            if (result.planned.task, result.planned.attempt) == (task, attempt):
                return SavedRun(batch, result, self.timelines.detail(batch, result, revision))
        return None

    def run(self, name: str, task: str, attempt: int):
        if not (found := self.attempt(name, task, attempt)):
            return None
        story, result = found.story, found.result
        saved = save_result(result)
        return RunDetail(
            run=describe_run(
                result, story.facts, live=found.batch.live, settings=read_settings(found.batch.folder)
            ),
            saved_answer=saved_answer(found.batch.folder, result, live=found.batch.live),
            match_source=saved.match_source,
            stop_reason=saved.stop_reason,
            image=saved.image,
            models=story.models,
            harness_started=story.harness_started,
            harness_ended=story.harness_ended,
            exit_code=story.exit_code if isinstance(result, Unfinished) else saved.exit_code,
            timeline=tuple(describe_turn(turn) for turn in story.turns),
            traffic=story.traffic,
            attempts=tuple(
                Attempt(attempt=other.planned.attempt, status=other.status)
                for other in found.batch.rows
                if other.planned.task == task
            ),
        )

    def find_turn(self, name: str, task: str, attempt: int, number: int, revision: str | None = None):
        if not (found := self.attempt(name, task, attempt, revision)):
            return None
        turns = found.story.turns
        return turns[number - 1] if 0 < number <= len(turns) else None
