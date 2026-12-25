"""The saved batches and their runs, as the page asks for them."""

import logging
from collections import Counter, defaultdict
from collections.abc import Iterable, Set
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import final

from bench.attempts import Result, StopReason, Unfinished, charges_of, evidence_of, save_result
from bench.comparison import (
    Attempt,
    Average,
    Comparison,
    Means,
    Pair,
    baseline_attempts,
    costs,
    paired,
    spending_changes,
    suite_changes,
    suite_means,
)
from bench.conditions import conditions, identities, running_side
from bench.dashboard.answer import SavedAnswer, saved_answer
from bench.dashboard.digest import RunFacts, TrafficSlice
from bench.dashboard.runs import RunRow, describe_run, turn_counts
from bench.dashboard.timelines import Reading, Timelines
from bench.dashboard.turns import TurnRow, describe_turn
from bench.delivery import Spending, delivery, spending
from bench.frozen import frozen
from bench.results import (
    BATCH_NAME,
    Batch,
    Score,
    Scores,
    Snapshot,
    TaskScore,
    read_settings,
    scored,
    scores,
    snapshot,
)
from bench.suites.base import MatchSource, Model, Status

logger = logging.getLogger(__name__)

# The observed models of each compared task.
type Models = Iterable[Set[str | None]]


def observed_models(runs: Iterable[tuple[Result, RunFacts]]):
    """The models each task's scored runs called. None stands for a run without a known model."""
    models: defaultdict[str, set[str | None]] = defaultdict(set)
    for row, facts in runs:
        if scored(row.status):
            models[row.planned.task].update(facts.models or (None,))
    return frozen({task: frozenset(names) for task, names in models.items()})


def model_notes(scores: Scores, sample: Pair | None, old: Models, new: Models):
    """`old` and `new` hold the models of the tasks whose turns are compared."""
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
    left = set[str | None]().union(*old)
    right = set[str | None]().union(*new)
    if left != right or len(left) != 1 or None in left:
        yield f"Observed models on paired tasks {identities(left)} → {identities(right)}"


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


class BatchRow(Model):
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


class BatchSummary(Model):
    batch: BatchRow
    counts: frozendict[Status, int]
    spending: Spending
    seconds: float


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
    reading: Reading


@dataclass(frozen=True, slots=True)
class Side:
    """One batch of a comparison."""

    batch: Snapshot
    settings: Batch | None
    runs: tuple[RunRow, ...]
    models: frozendict[str, frozenset[str | None]]
    cost: Means
    turns: Means


def compare(before: Side, after: Side, scoring: Scores):
    old, new = before.batch, after.batch
    sample = paired(before.turns, after.turns)
    shared = before.turns.keys() & after.turns.keys()
    notes = (
        *conditions(old, new, before.settings, after.settings),
        *model_notes(
            scoring, sample, [before.models[task] for task in shared], [after.models[task] for task in shared]
        ),
    )
    return Comparison(
        running=running_side(old, new),
        baseline=baseline_attempts(old.rows, scoring),
        suites=suite_changes(
            scoring, old.rows, new.rows, cost=(before.cost, after.cost), turns=(before.turns, after.turns)
        ),
        cost=paired(before.cost, after.cost),
        turns=sample,
        spending=spending_changes(old.rows, new.rows),
        delivery=delivery(old, new, before.settings, after.settings),
        exclusions=scoring.exclusions,
        conditions=notes,
    )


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

    def side(self, batch: Snapshot, rows: Iterable[Result]):
        settings = read_settings(batch.folder)
        read = [(row, self.timelines.summary(batch, row)) for row in rows]
        runs = tuple(describe_run(row, facts, live=batch.live, settings=settings) for row, facts in read)
        return Side(batch, settings, runs, observed_models(read), costs(batch.rows), turn_counts(runs))

    def describe(self, batch: Snapshot, before: Snapshot | None):
        scoring = scores(batch.rows, before.rows if before else None)
        after = self.side(batch, batch.rows)
        comparison = None
        if before:
            # Reading a timeline is slow, so only runs that can be paired are read.
            rows = [
                row
                for row in before.rows
                if row.planned.task in after.turns and scored(row.status) and charges_of(row)
            ]
            comparison = compare(self.side(before, rows), after, scoring)
        return BatchDetail(
            batch=describe_batch(batch, after.settings, scoring.suites),
            tasks=scoring.tasks,
            cost=frozen(suite_means(after.cost)),
            turns=frozen(suite_means(after.turns)),
            runs=after.runs,
            comparison=comparison,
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
            stop_reason=saved.stop_reason,
            image=saved.image,
            models=story.models,
            harness_started=story.harness_started,
            harness_ended=story.harness_ended,
            exit_code=story.exit_code if isinstance(result, Unfinished) else saved.exit_code,
            timeline=tuple(describe_turn(turn) for turn in story.turns),
            traffic=found.reading.traffic,
            attempts=tuple(
                Attempt(attempt=other.planned.attempt, status=other.status)
                for other in found.batch.rows
                if other.planned.task == task
            ),
        )

    def find_turn(self, name: str, task: str, attempt: int, number: int, revision: str | None = None):
        if not (found := self.attempt(name, task, attempt, revision)):
            return None
        turns = found.reading.story.turns
        return turns[number - 1] if 0 < number <= len(turns) else None
