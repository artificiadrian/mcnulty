"""What the dashboard shows: saved batches, and each run's timeline grouped into the agent's turns."""

import logging
import re
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from stat import S_ISREG
from statistics import mean
from threading import Lock
from typing import Literal

from pydantic import TypeAdapter, ValidationError

from bench.capture import events
from bench.capture.events import EVENT, TimelineEvent
from bench.dashboard.story import Digest, Story, TurnRow, describe_turn, tell
from bench.results import (
    Batch,
    Difference,
    Exclusions,
    Result,
    Score,
    Scores,
    Snapshot,
    TaskScore,
    attempt_folder,
    describe_difference,
    scored,
    scores,
    snapshot,
)
from bench.suites.base import Answer, Model, Status

# The page's statuses: Bench's own, and these two for what is unfinished in a live batch.
type Shown = Status | Literal["running", "waiting"]
BATCH_NAME = re.compile(r"\d{8}-\d{6}-\d{6}")

SETTINGS = TypeAdapter(Batch)

logger = logging.getLogger(__name__)


def read_events(lines: Iterable[bytes], *, live: bool) -> Iterator[TimelineEvent]:
    number = 0
    for number, line in enumerate(lines, start=1):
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
            yield row
    if not number and not live:
        yield events.Loss(text="Timeline empty")


def read_story(run_dir: Path, *, live: bool = False):
    path = run_dir / "events.jsonl"
    try:
        regular = S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        regular = False
    if not regular:
        return Story(coverage=("Timeline missing",))
    with path.open("rb") as file:
        return tell(read_events(file, live=live))


type Source = tuple[int, int, int, int, bool]


def identity(path: Path, *, live: bool) -> Source:
    stat = path.lstat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, live


@dataclass(frozen=True, slots=True)
class Version:
    source: Source
    facts: Digest


type Save[T] = Callable[[Path, Version, Story], T]
SUMMARY_LIMIT = 4096
STORY_LIMIT = 8


class Timelines:
    """One version per path. Only detail reads affect which stories stay open."""

    def __init__(self):
        self.lock = Lock()
        self.summaries: OrderedDict[Path, Version] = OrderedDict()
        self.stories: OrderedDict[Path, Story] = OrderedDict()

    def summary(self, batch: Snapshot, row: Result) -> Digest:
        return self._read(batch, row, self.summaries, self._summarize).facts

    def detail(self, batch: Snapshot, row: Result) -> Story:
        return self._read(batch, row, self.stories, self._retain)

    def _cached[T](self, path: Path, stamp: Source, cache: OrderedDict[Path, T]) -> T | None:
        version = self.summaries.get(path)
        if version and version.source == stamp and (saved := cache.get(path)):
            cache.move_to_end(path)
            return saved
        return None

    def _read[T](self, batch: Snapshot, row: Result, cache: OrderedDict[Path, T], save: Save[T]) -> T | Story:
        live = batch.live and row.status == Status.INCOMPLETE
        try:
            run_dir = attempt_folder(batch.folder, row)
            path = run_dir / "events.jsonl"
            for _ in range(2):
                with self.lock:
                    stamp = identity(path, live=live)
                    if saved := self._cached(path, stamp, cache):
                        return saved
                story = read_story(run_dir, live=live)
                version = Version(stamp, story.facts)
                with self.lock:
                    if identity(path, live=live) != stamp:
                        continue
                    return self._cached(path, stamp, cache) or save(path, version, story)
        except FileNotFoundError:
            return Story(coverage=() if live else ("Timeline missing",))
        except ValueError, OSError:
            return Story(coverage=("Timeline unreadable",))
        return Story(coverage=("Timeline unreadable",))

    def _summarize(self, path: Path, version: Version, _story: Story):
        if (old := self.summaries.get(path)) and old.source != version.source:
            self.stories.pop(path, None)
        self.summaries[path] = version
        self.summaries.move_to_end(path)
        if len(self.summaries) > SUMMARY_LIMIT:
            oldest = next(key for key in self.summaries if key not in self.stories)
            del self.summaries[oldest]
        return version

    def _retain(self, path: Path, version: Version, story: Story):
        self._summarize(path, version, story)
        self.stories[path] = story
        self.stories.move_to_end(path)
        if len(self.stories) > STORY_LIMIT:
            self.stories.popitem(last=False)
        return story


class RunRow(Model):
    facts: Digest
    task: str
    attempt: int
    status: Shown
    detail: str
    seconds: float
    usd: float | None
    image: str | None
    grade: Status | None
    submitted: bool | None
    answer_present: bool | None
    has_flag: bool


def describe_run(saved: Result, facts: Digest, *, live: bool):
    if saved.coverage:
        facts = facts.model_copy(update={"coverage": facts.coverage + saved.coverage})
    status: Shown = saved.status
    if status == Status.INCOMPLETE and live:
        # One run at a time has started without a saved result.
        status = "running" if facts.started else "waiting"
    return RunRow(
        facts=facts,
        task=saved.task,
        attempt=saved.attempt,
        status=status,
        detail=saved.detail if status not in ("running", "waiting") else "",
        seconds=saved.seconds,
        usd=facts.spent if status == "running" and not facts.coverage and not facts.uncertain else saved.usd,
        image=saved.image,
        grade=saved.grade,
        submitted=saved.submitted,
        answer_present=saved.answer_present,
        has_flag=saved.answer is Answer.FLAG,
    )


def read_summary(folder: Path):
    try:
        return snapshot(folder)
    except OSError:
        return None
    except ValidationError:
        logger.warning("%s has a summary.json the dashboard cannot read", folder.name)
        return None


def read_settings(folder: Path):
    try:
        path = folder / "batch.json"
        return None if path.is_symlink() else SETTINGS.validate_json(path.read_bytes())
    except OSError, ValidationError:
        return None


class Average(Model):
    usd: float
    turns: float
    runs: int


class Usage(Model):
    shared: int
    before: Average
    after: Average


class SuiteChange(Difference):
    usage: Usage | None


class Comparison(Model):
    suites: tuple[SuiteChange, ...]
    usage: Usage | None
    exclusions: tuple[Exclusions, ...]
    conditions: tuple[str, ...]


def graded_cost(run: Result | RunRow):
    return run.usd if scored(run.status) else None


def usage_cost(run: RunRow):
    return graded_cost(run) if run.facts.started and not run.facts.coverage else None


def task_usage(runs: Iterable[RunRow]):
    """Average known charges and turns over graded attempts with a timeline."""
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for run in runs:
        if (usd := usage_cost(run)) is not None:
            grouped[run.task].append(Average(usd=usd, turns=run.facts.turns, runs=1))
    return {task: average(group) for task, group in grouped.items()}


def average(values: list[Average]):
    return Average(
        usd=mean(item.usd for item in values),
        turns=mean(item.turns for item in values),
        runs=sum(item.runs for item in values),
    )


def suite_usage(tasks: dict[str, Average]):
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for task, value in tasks.items():
        grouped[task.partition("/")[0]].append(value)
    return {suite: average(group) for suite, group in grouped.items()}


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


def conditions(before: Snapshot, after: Snapshot, current: Batch | None):
    yield from settings_changes(read_settings(before.folder), current)
    old = {row.image for row in before.rows if row.status != Status.INCOMPLETE}
    new = {row.image for row in after.rows if row.status != Status.INCOMPLETE}
    if old != new or len(old) != 1 or None in old:
        yield f"Image IDs {identities(old)} → {identities(new)}"


def observed_models(runs: list[RunRow], shared: set[str]):
    return {
        model
        for row in runs
        if row.task in shared and usage_cost(row) is not None
        for model in row.facts.models or (None,)
    }


def compare(scored: Scores, old: dict[str, Average], new: dict[str, Average], notes: tuple[str, ...]):
    shared = old.keys() & new.keys()

    def usage(suite: str | None = None):
        tasks = [task for task in shared if suite is None or task.startswith(f"{suite}/")]
        if not tasks:
            return None
        return Usage(
            shared=len(tasks),
            before=average([old[task] for task in tasks]),
            after=average([new[task] for task in tasks]),
        )

    return Comparison(
        suites=tuple(
            SuiteChange(
                suite=row.suite,
                before=row.before,
                after=row.after,
                change=row.change,
                error=row.error,
                shared=row.shared,
                before_runs=row.before_runs,
                after_runs=row.after_runs,
                usage=usage(row.suite),
            )
            for row in scored.differences
        ),
        usage=usage(),
        exclusions=scored.exclusions,
        conditions=notes,
    )


def dollars(usd: float):
    return "<$0.0001" if 0 < usd < 0.0001 else f"${usd:.4f}"


def describe_comparison(comparison: Comparison):
    if not comparison.suites:
        yield "no task was scored in both batches"
    for row in comparison.suites:
        yield describe_difference(row)
        usage = row.usage
        before = usage.before.runs if usage else 0
        after = usage.after.runs if usage else 0
        yield (
            f"  Usage on {usage.shared if usage else 0} shared tasks, "
            f"{before}/{row.before_runs} → {after}/{row.after_runs} scored runs"
        )
        if usage:
            yield (
                f"  Per run {dollars(usage.before.usd)} → {dollars(usage.after.usd)}, "
                f"{usage.before.turns:.1f} → {usage.after.turns:.1f} turns"
            )
    for skipped in comparison.exclusions:
        yield (
            f"{skipped.suite} exclusions: {skipped.baseline_only} baseline only, "
            f"{skipped.batch_only} batch only, shared but unscored "
            f"{skipped.baseline_unscored} baseline, {skipped.batch_unscored} batch"
        )
    for line in comparison.conditions:
        yield line if line.isprintable() else ascii(line)


class BatchRow(Model):
    name: str
    live: bool
    settings: Batch | None
    scores: tuple[Score, ...]


class BatchSummary(BatchRow):
    stopped: bool


class BatchDetail(BatchRow):
    tasks: dict[str, TaskScore]
    usage: dict[str, Average]
    runs: list[RunRow]
    comparison: Comparison | None


class Attempt(Model):
    attempt: int
    status: Status


class RunDetail(Model):
    run: RunRow
    models: tuple[str, ...]
    harness_started: datetime | None
    harness_ended: datetime | None
    exit_code: int | None
    timeline: list[TurnRow]
    attempts: list[Attempt]


@dataclass(frozen=True, slots=True)
class SavedRun:
    batch: Snapshot
    result: Result
    story: Story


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
                    name=name,
                    live=batch.live,
                    settings=read_settings(batch.folder),
                    scores=scores(batch.rows).suites,
                    stopped=not batch.live
                    and any(row.status in (Status.INCOMPLETE, Status.CANCELLED) for row in batch.rows),
                )

    def batch(self, name: str, against: str | None):
        if not (batch := self.find(name)):
            return None
        before = self.find(against) if against else None
        return self.describe(batch, before)

    def describe(self, batch: Snapshot, before: Snapshot | None):
        scored = scores(batch.rows, before.rows if before else None)
        settings = read_settings(batch.folder)
        runs = [self.row(batch, row) for row in batch.rows]
        usage = task_usage(runs)
        comparison = None
        if before:
            old = [
                self.row(before, row)
                for row in before.rows
                if row.task in usage and graded_cost(row) is not None
            ]
            previous = task_usage(old)
            notes = list(conditions(before, batch, settings))
            if shared := previous.keys() & usage.keys():
                left = observed_models(old, shared)
                right = observed_models(runs, shared)
                if left != right or len(left) != 1 or None in left:
                    notes.append(f"Observed models in usage sample {identities(left)} → {identities(right)}")
            comparison = compare(scored, previous, usage, tuple(notes))
        return BatchDetail(
            name=batch.folder.name,
            live=batch.live,
            settings=settings,
            scores=scored.suites,
            tasks=dict(scored.tasks),
            usage=suite_usage(usage),
            runs=runs,
            comparison=comparison,
        )

    def row(self, batch: Snapshot, row: Result):
        return describe_run(row, self.timelines.summary(batch, row), live=batch.live)

    def attempt(self, name: str, task: str, attempt: int):
        if not (batch := self.find(name)):
            return None
        for result in batch.rows:
            if (result.task, result.attempt) == (task, attempt):
                return SavedRun(batch, result, self.timelines.detail(batch, result))
        return None

    def run(self, name: str, task: str, attempt: int):
        if not (found := self.attempt(name, task, attempt)):
            return None
        story = found.story
        return RunDetail(
            run=describe_run(found.result, story.facts, live=found.batch.live),
            models=story.models,
            harness_started=story.harness_started,
            harness_ended=story.harness_ended,
            exit_code=story.exit_code,
            timeline=[describe_turn(turn) for turn in story.turns],
            attempts=[
                Attempt(attempt=other.attempt, status=other.status)
                for other in found.batch.rows
                if other.task == task
            ],
        )

    def find_turn(self, name: str, task: str, attempt: int, number: int):
        if not (found := self.attempt(name, task, attempt)):
            return None
        turns = found.story.turns
        return turns[number - 1] if 0 < number <= len(turns) else None
