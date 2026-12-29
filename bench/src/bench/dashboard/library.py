"""The saved batches and their runs, as the page asks for them."""

import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal, final

from bench.analysis.comparison import (
    Average,
    Comparison,
    compare,
    describe_side,
    paired_rows,
    priced,
    suite_means,
)
from bench.analysis.delivery import Spending, spending
from bench.analysis.digest import TrafficSlice
from bench.analysis.gaps import GapLine
from bench.analysis.scores import Score, TaskScore, scores
from bench.analysis.timelines import Reading, Timelines
from bench.capture.events import HarnessEnded
from bench.dashboard.answer import SavedAnswer, saved_answer
from bench.dashboard.runs import RunRow, Shown, describe_run, shown_status
from bench.dashboard.turns import TurnRow, describe_turn
from bench.records import Record, frozen
from bench.saved.attempts import Result, SavedAttempt, Unfinished, evidence_of, save_result
from bench.saved.batches import BATCH_NAME, Batch, Snapshot, read_settings, snapshot
from bench.suites.base import suite_of
from bench.verdicts import MatchSource, Status

logger = logging.getLogger(__name__)


def read_batch(folder: Path):
    try:
        return snapshot(folder)
    except OSError:
        return None
    except ValueError:
        logger.warning("%s has a summary.json the dashboard cannot read", folder.name)
        return None


class BatchState(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"
    """It ended before all its runs did."""
    COMPLETED = "completed"


class BatchRow(Record):
    name: str
    state: BatchState
    settings: Batch | None
    scores: tuple[Score, ...]


def describe_batch(batch: Snapshot, settings: Batch | None, suites: tuple[Score, ...]):
    if batch.live:
        state = BatchState.RUNNING
    elif any(row.status in (Status.INCOMPLETE, Status.CANCELLED) for row in batch.rows):
        state = BatchState.STOPPED
    else:
        state = BatchState.COMPLETED
    return BatchRow(name=batch.folder.name, state=state, settings=settings, scores=suites)


class BatchSummary(Record):
    batch: BatchRow
    counts: frozendict[Status, int]
    spending: Spending
    seconds: float


class BatchDetail(Record):
    batch: BatchRow
    tasks: frozendict[str, TaskScore]
    cost: frozendict[str, Average]
    turns: frozendict[str, Average]
    """By suite. A suite is left out while one of its timelines is still read."""
    runs: tuple[RunRow, ...]
    comparison: Comparison | None


def describe_exit(end: HarnessEnded | SavedAttempt | None):
    if end is None:
        return None
    return "timeout" if end.timed_out else end.exit_code


class AttemptRow(Record):
    attempt: int
    status: Shown


class RunDetail(Record):
    run: RunRow
    saved_answer: SavedAnswer
    match_source: MatchSource | None
    image: str | None
    models: tuple[str, ...]
    harness_started: datetime | None
    harness_ended: datetime | None
    exit: int | Literal["timeout"] | None
    """The harness's exit code, or that Bench's timeout stopped it. None when unknown."""
    timeline: tuple[TurnRow, ...]
    unplaced_gaps: tuple[GapLine, ...]
    """What could not be recorded outside any turn."""
    traffic: tuple[TrafficSlice, ...]
    attempts: tuple[AttemptRow, ...]


@dataclass(frozen=True, slots=True)
class SavedRun:
    batch: Snapshot
    result: Result
    reading: Reading


PATIENCE = 0.1
"""Short timelines are read within it, so their batch opens complete."""


@final
class Library:
    """Only dated batch folders and the attempts listed in their summaries are accessible."""

    def __init__(self, root: Path, patience: float = PATIENCE):
        """`patience` is how many seconds a batch waits for timelines that are not read yet."""
        self.root = root
        self.patience = patience
        self.timelines = Timelines()

    def find(self, name: str):
        folder = self.root / name
        if not BATCH_NAME.fullmatch(name) or folder.is_symlink() or (folder / "summary.json").is_symlink():
            return None
        return read_batch(folder)

    def batches(self):
        names = sorted((path.name for path in self.root.glob("*")), reverse=True)
        for name in names:
            if batch := self.find(name):
                yield BatchSummary(
                    batch=describe_batch(batch, read_settings(batch.folder), scores(batch.rows).suites),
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
        rows = paired_rows(before, batch) if before else []
        facts = self.timelines.gather(
            [*((batch, row) for row in batch.rows), *((before, row) for row in rows if before)], self.patience
        )
        split = len(batch.rows)
        after = describe_side(batch, tuple(zip(batch.rows, facts[:split], strict=True)))
        unread = {suite_of(row.planned.task) for row, seen in after.runs if seen is None and priced(row)}
        turns = suite_means(after.turns)
        return BatchDetail(
            batch=describe_batch(batch, after.settings, scoring.suites),
            tasks=scoring.tasks,
            cost=suite_means(after.cost),
            turns=frozen({suite: mean for suite, mean in turns.items() if suite not in unread}),
            runs=tuple(
                describe_run(row, facts, live=batch.live, settings=after.settings)
                for row, facts in after.runs
            ),
            comparison=compare(
                describe_side(before, tuple(zip(rows, facts[split:], strict=True))), after, scoring
            )
            if before
            else None,
        )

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
        story, result = found.reading.story, found.result
        saved = save_result(result)
        return RunDetail(
            run=describe_run(
                result, found.reading.facts, live=found.batch.live, settings=read_settings(found.batch.folder)
            ),
            saved_answer=saved_answer(found.batch.folder, result, live=found.batch.live),
            match_source=saved.match_source,
            image=saved.image,
            models=story.models,
            harness_started=story.harness_started,
            harness_ended=story.end.time if story.end else None,
            exit=describe_exit(story.end if isinstance(result, Unfinished) else saved),
            timeline=tuple(describe_turn(turn) for turn in story.turns),
            unplaced_gaps=story.gaps,
            traffic=found.reading.traffic,
            attempts=tuple(
                self.describe_attempt(found, other)
                for other in found.batch.rows
                if other.planned.task == task
            ),
        )

    def describe_attempt(self, found: SavedRun, other: Result):
        # A second read of the open run could be newer than the timeline the page gets.
        opened = other is found.result
        facts = found.reading.facts if opened else self.timelines.ready(found.batch, other)
        status = shown_status(other, facts, live=found.batch.live)
        return AttemptRow(attempt=other.planned.attempt, status=status)

    def find_turn(self, name: str, task: str, attempt: int, number: int, revision: str | None = None):
        if not (found := self.attempt(name, task, attempt, revision)):
            return None
        turns = found.reading.story.turns
        return turns[number - 1] if 0 < number <= len(turns) else None
