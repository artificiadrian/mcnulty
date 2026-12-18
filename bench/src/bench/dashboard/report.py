"""What the dashboard shows: saved batches, and each run's timeline grouped into the agent's turns."""

import logging
import re
from collections import OrderedDict, defaultdict
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from statistics import mean
from threading import Lock
from typing import Literal

from pydantic import TypeAdapter, ValidationError

from bench.capture import events
from bench.capture.events import EVENT, TimelineEvent
from bench.dashboard.story import Digest, Story, TurnRow, describe_turn, digest, tell
from bench.results import (
    Batch,
    Difference,
    Result,
    Score,
    TaskScore,
    attempt_folder,
    scored,
    scores,
    snapshot,
)
from bench.suites.base import Answer, Model, Status

# The page's statuses: Bench's own, and these two for what is unfinished in a live batch.
type Shown = Status | Literal["running", "waiting"]
BATCH_NAME = re.compile(r"\d{8}-\d{6}-\d{6}")

logger = logging.getLogger(__name__)


def read_story(run_dir: Path, *, live: bool = False):
    path = run_dir / "events.jsonl"
    rows: list[TimelineEvent] = []
    try:
        if not path.is_file(follow_symlinks=False):
            return Story(coverage=["Timeline missing"])
        with path.open("rb") as file:
            for number, line in enumerate(file, start=1):
                try:
                    row = EVENT.validate_json(line)
                    if row.time.tzinfo is None:
                        rows.append(events.Loss(text=f"events.jsonl line {number} has no time zone"))
                    else:
                        rows.append(row)
                except ValidationError as error:
                    if live and not line.endswith(b"\n") and error.errors()[0]["type"] == "json_invalid":
                        break
                    rows.append(events.Loss(text=f"Invalid events.jsonl line {number}"))
    except OSError:
        return Story(coverage=["Timeline unreadable"])
    if not rows:
        return Story(coverage=[] if live else ["Timeline empty"])
    return tell(rows)


type Source = tuple[int, int, int, int, bool]


def identity(path: Path, *, live: bool) -> Source:
    stat = path.lstat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, live


class Timelines:
    """Retain a single version per file. A batch scan never displaces a full story."""

    def __init__(self):
        self.lock = Lock()
        self.summaries: OrderedDict[Path, tuple[Source, Digest]] = OrderedDict()
        self.stories: OrderedDict[Path, Story] = OrderedDict()

    def read(self, folder: Path, row: Result, *, live: bool, detail: bool):
        live = live and row.status == Status.INCOMPLETE
        try:
            run_dir = attempt_folder(folder, row)
            path = run_dir / "events.jsonl"
            stamp = identity(path, live=live)
            with self.lock:
                saved = self.summaries.get(path)
                if saved and saved[0] == stamp:
                    self.summaries.move_to_end(path)
                    if path in self.stories:
                        self.stories.move_to_end(path)
                        return saved[1], self.stories[path]
                    if not detail:
                        return saved[1], None
            story = read_story(run_dir, live=live)
        except FileNotFoundError:
            story = Story(coverage=[] if live else ["Timeline missing"])
            return digest(story), story
        except ValueError, OSError:
            story = Story(coverage=["Timeline unreadable"])
            return digest(story), story
        facts = digest(story)
        with self.lock:
            try:
                if identity(path, live=live) != stamp:
                    return facts, story
            except OSError:
                return facts, story
            saved = self.summaries.get(path)
            if not saved or saved[0] != stamp:
                self.stories.pop(path, None)
                self.summaries[path] = stamp, facts
                self.summaries.move_to_end(path)
                if len(self.summaries) > 4096:
                    removed, _ = self.summaries.popitem(last=False)
                    self.stories.pop(removed, None)
            if detail:
                self.stories[path] = story
                if len(self.stories) > 8:
                    self.stories.popitem(last=False)
        return facts, story


class RunRow(Model):
    facts: Digest
    task: str
    attempt: int
    status: Shown
    detail: str
    seconds: float
    usd: float | None
    image: str | None
    submitted: bool | None
    has_flag: bool


def describe_run(saved: Result, facts: Digest, *, live: bool):
    if saved.coverage:
        facts = facts.model_copy(update={"coverage": [*facts.coverage, *saved.coverage]})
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
        usd=facts.spent if status == "running" and not facts.coverage else saved.usd,
        image=saved.image,
        submitted=saved.submitted,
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
        return None if path.is_symlink() else TypeAdapter(Batch).validate_json(path.read_bytes())
    except OSError, ValidationError:
        return None


class Average(Model):
    usd: float
    turns: float


class Usage(Model):
    shared: int
    before: Average
    after: Average


class SuiteChange(Difference):
    usage: Usage | None


class Comparison(Model):
    suites: list[SuiteChange]
    usage: Usage | None


def graded_cost(run: Result | RunRow):
    return run.usd if scored(run.status) else None


def task_usage(runs: Iterable[RunRow]):
    """Average known charges and turns over graded attempts with a timeline."""
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for run in runs:
        if run.facts.started and not run.facts.coverage and (usd := graded_cost(run)) is not None:
            grouped[run.task].append(Average(usd=usd, turns=run.facts.turns))
    return {task: average(group) for task, group in grouped.items()}


def average(values: list[Average]):
    return Average(usd=mean(item.usd for item in values), turns=mean(item.turns for item in values))


def suite_usage(tasks: dict[str, Average]):
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for task, value in tasks.items():
        grouped[task.partition("/")[0]].append(value)
    return {suite: average(group) for suite, group in grouped.items()}


def compare(differences: list[Difference], old: dict[str, Average], new: dict[str, Average]):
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
        suites=[
            SuiteChange(
                suite=row.suite, change=row.change, error=row.error, shared=row.shared, usage=usage(row.suite)
            )
            for row in differences
        ],
        usage=usage(),
    )


class BatchRow(Model):
    name: str
    live: bool
    settings: Batch | None
    scores: list[Score]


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
    harness_started: datetime | None
    harness_ended: datetime | None
    exit_code: int | None
    timeline: list[TurnRow]
    attempts: list[Attempt]


class Library:
    """The batches in one folder. Names from a request are only ever looked up, never joined to a path."""

    def __init__(self, root: Path):
        self.root = root
        self.timelines = Timelines()

    def find(self, name: str):
        folder = self.root / name
        if not BATCH_NAME.fullmatch(name) or folder.is_symlink() or (folder / "summary.json").is_symlink():
            return None
        saved = read_summary(folder)
        return None if saved is None else (folder, saved.rows, saved.live)

    def batches(self):
        names = sorted((path.name for path in self.root.glob("*")), reverse=True)
        for name in names:
            if found := self.find(name):
                folder, saved, live = found
                yield BatchSummary(
                    name=name,
                    live=live,
                    settings=read_settings(folder),
                    scores=scores(saved).suites,
                    stopped=not live
                    and any(row.status in (Status.INCOMPLETE, Status.CANCELLED) for row in saved),
                )

    def batch(self, name: str, against: str | None):
        if not (found := self.find(name)):
            return None
        folder, saved, live = found
        before = self.find(against) if against else None
        scored = scores(saved, before[1] if before else ())
        runs = list(self.rows(folder, saved, live=live))
        usage = task_usage(runs)
        comparison = None
        if before:
            baseline, results, _ = before
            paired = (row for row in results if row.task in usage and graded_cost(row) is not None)
            old = self.rows(baseline, paired, live=False)
            comparison = compare(scored.differences, task_usage(old), usage)
        return BatchDetail(
            name=name,
            live=live,
            settings=read_settings(folder),
            scores=scored.suites,
            tasks=scored.tasks,
            usage=suite_usage(usage),
            runs=runs,
            comparison=comparison,
        )

    def rows(self, folder: Path, saved: Iterable[Result], *, live: bool):
        for row in saved:
            facts, _ = self.timelines.read(folder, row, live=live, detail=False)
            yield describe_run(row, facts, live=live)

    @staticmethod
    def run_dir(folder: Path, result: Result):
        return attempt_folder(folder, result)

    def attempt(self, name: str, task: str, attempt: int):
        if not (found := self.find(name)):
            return None
        folder, saved, live = found
        for result in saved:
            if (result.task, result.attempt) == (task, attempt):
                facts, story = self.timelines.read(folder, result, live=live, detail=True)
                if story is None:
                    return None
                return saved, describe_run(result, facts, live=live), story
        return None

    def run(self, name: str, task: str, attempt: int):
        if not (found := self.attempt(name, task, attempt)):
            return None
        saved, row, story = found
        return RunDetail(
            run=row,
            harness_started=story.harness_started,
            harness_ended=story.harness_ended,
            exit_code=story.exit_code,
            timeline=[describe_turn(turn) for turn in story.turns],
            attempts=[
                Attempt(attempt=other.attempt, status=other.status) for other in saved if other.task == task
            ],
        )

    def find_turn(self, name: str, task: str, attempt: int, number: int):
        if not (found := self.attempt(name, task, attempt)):
            return None
        turns = found[2].turns
        return turns[number - 1] if 0 < number <= len(turns) else None
