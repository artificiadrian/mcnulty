"""The saved batches and their runs, as the page asks for them."""

import logging
from collections import Counter
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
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
from bench.analysis.database import Database, open_timeline
from bench.analysis.delivery import Spending, spending
from bench.analysis.gaps import GapLine
from bench.analysis.opened import Opened, open_turn
from bench.analysis.scores import Score, TaskScore, scores
from bench.analysis.story import HarnessEnd, read_origin
from bench.analysis.timelines import UNREADABLE, Reading, Timelines
from bench.analysis.traffic import TrafficSlice
from bench.dashboard.answer import SavedAnswer, saved_answer
from bench.dashboard.runs import RunRow, Shown, describe_run, shown_status
from bench.dashboard.turns import TurnRow, describe_turn, read_revision
from bench.records import Record, frozen
from bench.saved.attempts import Result, SavedAttempt, Unfinished, evidence_of, listed, save_result
from bench.saved.batches import BATCH_NAME, Batch, Snapshot, attempt_folder, read_settings, snapshot
from bench.suites.base import suite_of
from bench.verdicts import MatchSource, Status

logger = logging.getLogger(__name__)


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


def describe_exit(end: HarnessEnd | SavedAttempt | None):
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
    version: str | None
    """Names this state of a live run. A page that asks with it gets only what changed since."""
    whole: bool
    """False when `timeline` and `traffic` hold only the turns and slices that changed."""
    timeline: tuple[TurnRow, ...]
    unplaced_gaps: tuple[GapLine, ...]
    """What could not be recorded outside any turn."""
    traffic: tuple[TrafficSlice, ...]
    attempts: tuple[AttemptRow, ...]


@dataclass(frozen=True, slots=True)
class Listed:
    batch: Snapshot
    result: Result


class AbsentError(Exception):
    """There is no such run, turn or request, or its timeline cannot be read."""


class RevisionError(Exception):
    """The page's turn is not from this timeline."""


@dataclass(frozen=True, slots=True)
class OpenedTurn:
    """Usable until its timeline is closed again."""

    database: Database
    turn: Opened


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
        self.refused: set[str] = set()
        """Batches whose summary cannot be read."""
        self.reported: set[str] = set()
        """Those with a warning in the log. The page asks for the list every few seconds."""

    def find(self, name: str):
        folder = self.root / name
        if not BATCH_NAME.fullmatch(name) or folder.is_symlink() or (folder / "summary.json").is_symlink():
            return None
        try:
            return snapshot(folder)
        except OSError:
            return None
        except ValueError:
            self.refused.add(name)
            return None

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
        self.report()

    def report(self):
        """Log once, and together, which batches the list leaves out."""
        if new := sorted(self.refused - self.reported, reverse=True):
            self.reported.update(new)
            what = "1 batch is" if len(new) == 1 else f"{len(new)} batches are"
            logger.warning(
                "%s missing from the page, because Bench cannot read the summary.json of %s",
                what,
                listed(new),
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

    def attempt(self, name: str, task: str, attempt: int):
        if not (batch := self.find(name)):
            return None
        for result in batch.rows:
            if (result.planned.task, result.planned.attempt) == (task, attempt):
                return Listed(batch, result)
        return None

    def run(self, name: str, task: str, attempt: int, since: str | None = None):
        """A run, or only what changed in a live one since the version that the page has."""
        if not (listed := self.attempt(name, task, attempt)):
            return None
        found = SavedRun(listed.batch, listed.result, self.timelines.detail(listed.batch, listed.result))
        story, result = found.reading.story, found.result
        news = found.reading.since(since)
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
            version=found.reading.marks.version if found.reading.marks else None,
            whole=news.whole,
            timeline=tuple(describe_turn(turn, story.origin) for turn in news.turns),
            unplaced_gaps=story.gaps,
            traffic=news.traffic,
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

    @contextmanager
    def open_run(self, name: str, task: str, attempt: int) -> Generator[Database]:
        """Raises `AbsentError` when there is no such run with a timeline that can be read."""
        listed = self.attempt(name, task, attempt)
        if listed is None:
            raise AbsentError
        with ExitStack() as opened:
            try:
                run_dir = attempt_folder(listed.batch.folder, listed.result.planned)
                database = opened.enter_context(open_timeline(run_dir))
            except UNREADABLE as error:
                raise AbsentError from error
            yield database

    @contextmanager
    def open_turn(
        self, name: str, task: str, attempt: int, number: int, revision: str
    ) -> Generator[OpenedTurn]:
        """A turn as it was at the revision that the page has.

        Raises `RevisionError` when this timeline has no such revision, as after the attempt was repeated.
        """
        with self.open_run(name, task, attempt) as database:
            named = read_revision(revision)
            if named is None or named[0] != read_origin(database):
                raise RevisionError
            turn = open_turn(database, number, named[1])
            if turn is None:
                raise AbsentError
            yield OpenedTurn(database, turn)
