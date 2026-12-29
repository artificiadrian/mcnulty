"""A turn as the page shows it: its row in the list, and its code, output and requests once opened."""

import re
from datetime import datetime
from typing import NamedTuple

from bench.analysis.database import Database, Moment
from bench.analysis.exchanges import (
    Bars,
    CallbackPreview,
    RequestPreview,
    draw_bars,
    list_callbacks,
    list_requests,
)
from bench.analysis.opened import (
    IN_TURN,
    KeptCall,
    Opened,
    Step,
    read_answer,
    read_compaction,
    read_error,
    read_steps,
)
from bench.analysis.printed import Printed
from bench.analysis.story import Turn, TurnFacts, labelled
from bench.capture import events
from bench.records import Record

# Harness output can run to megabytes; the page gets only this much of each call and output.
SHOWN_CHARS = 100_000

# A target can call back in a loop. The row still counts every callback.
SHOWN_CALLBACKS = 100

# An agent can check guessed flags in a loop.
SHOWN_CHECKS = 100

# The page asks for every row each second while a run is live, and a row shows one line.
FIRST_LINE_CHARS = 300

REVISION = re.compile(r"\d{1,15}-\d{1,15}", re.ASCII)


class TurnRow(Record):
    """A turn's row in the list. Its code, output and requests are loaded when it is opened."""

    facts: TurnFacts
    revision: str
    first_line: str
    rejected: bool
    """The turn asked to shorten its context, and McNulty refused."""
    answered: bool
    output_count: int
    statuses: frozendict[str, int]
    callbacks: int


def shorten(text: str):
    """The start of a long text, with a note of how much there was."""
    if len(text) <= SHOWN_CHARS:
        return text
    return f"{text[:SHOWN_CHARS]}… (first {SHOWN_CHARS:,} of {len(text):,} characters)"


def name_revision(origin: int, turn: Turn):
    """Names what a turn holds. The run's origin keeps a repeated attempt's turns apart from the earlier
    attempt's."""
    return f"{origin}-{turn.revision}"


def read_revision(revision: str):
    """The origin and the row of a revision, None for a text that names none."""
    origin, _, row = revision.partition("-")
    return (int(origin), int(row)) if REVISION.fullmatch(revision) else None


def describe_turn(turn: Turn, origin: int):
    facts = turn.facts
    failure = facts.failure and facts.failure.model_copy(update={"message": shorten(facts.failure.message)})
    code = turn.code
    return TurnRow(
        facts=facts.model_copy(update={"thought": shorten(facts.thought), "failure": failure}),
        revision=name_revision(origin, turn),
        first_line=code if len(code) <= FIRST_LINE_CHARS else f"{code[:FIRST_LINE_CHARS]}…",
        rejected=turn.rejected,
        answered=turn.answered,
        output_count=turn.output_count,
        statuses=turn.statuses,
        callbacks=turn.callbacks,
    )


class Clipped(Record):
    """The start of a text that may be too long for the page, with the size of all of it."""

    text: str
    lines: int
    chars: int


def clip(text: str):
    return Clipped(text=text[:SHOWN_CHARS], lines=text.count("\n") + 1, chars=len(text))


class ClippedCall(Record):
    name: str
    code: Clipped
    language: events.Language | None


class ClippedOutput(Clipped):
    """An output without McNulty's header, and what the header said."""

    call: int | None
    exit: int | None


def clip_output(output: Printed):
    start = clip(output.text)
    return ClippedOutput(
        text=start.text, lines=start.lines, chars=start.chars, call=output.call, exit=output.exit
    )


class ClippedStep(Record):
    call: ClippedCall | None
    output: ClippedOutput | None


class ClippedCompaction(Record):
    notes: Clipped
    kept: tuple[KeptCall, ...]


class PackageRow(Record):
    """A Python package file that the harness downloaded."""

    time: datetime
    file: str
    size: int


class FlagCheckRow(Record):
    time: datetime
    correct: bool


class FlagChecks(Record):
    """The flags that the harness checked during a turn."""

    total: int
    last: tuple[FlagCheckRow, ...]
    """The turn's last checks, because an agent stops after a correct one."""


class TurnDetail(Record):
    answer: str
    steps: tuple[ClippedStep, ...]
    chart: Bars
    requests: tuple[RequestPreview, ...]
    callbacks: tuple[CallbackPreview, ...]
    """The turn's first callbacks."""
    packages: tuple[PackageRow, ...]
    flag_checks: FlagChecks
    error: Clipped | None
    """The body of a failed model call."""
    compaction: ClippedCompaction | None


class PackageLine(NamedTuple):
    time: Moment
    file: str
    size: int


class CheckLine(NamedTuple):
    time: Moment
    correct: bool


PACKAGES = f"SELECT time, file, bytes FROM package WHERE {IN_TURN} ORDER BY time, id"  # noqa: S608
CHECKS = f"SELECT count(*) FROM flag_check WHERE {IN_TURN}"  # noqa: S608
LAST_CHECKS = f"SELECT time, correct FROM flag_check WHERE {IN_TURN} ORDER BY time DESC, id DESC LIMIT ?"  # noqa: S608


def count_checks(database: Database, turn: Opened):
    [(total,)] = database.numbers(CHECKS, *turn.scope)
    last = tuple(database.rows(CheckLine, LAST_CHECKS, *turn.scope, SHOWN_CHECKS))
    return FlagChecks(
        total=total, last=tuple(FlagCheckRow(time=row.time, correct=row.correct) for row in reversed(last))
    )


def show_step(step: Step):
    call = step.call
    return ClippedStep(
        call=ClippedCall(name=labelled(call.name, call.choice), code=clip(call.text), language=call.language)
        if call
        else None,
        output=clip_output(step.output) if step.output else None,
    )


def show_turn(
    database: Database, turn: Opened, *, first: int = 0, limit: int | None = None, only_errors: bool = False
):
    """A turn with `limit` of its requests, from position `first` on."""
    error = read_error(database, turn)
    compaction = read_compaction(database, turn)
    return TurnDetail(
        answer=read_answer(database, turn),
        steps=tuple(show_step(step) for step in read_steps(database, turn)),
        chart=draw_bars(database, turn),
        requests=list_requests(database, turn, first=first, limit=limit, only_errors=only_errors),
        callbacks=list_callbacks(database, turn, SHOWN_CALLBACKS),
        packages=tuple(
            PackageRow(time=row.time, file=row.file, size=row.size)
            for row in database.rows(PackageLine, PACKAGES, *turn.scope)
        ),
        flag_checks=count_checks(database, turn),
        error=clip(error) if error is not None else None,
        compaction=ClippedCompaction(notes=clip(compaction.notes), kept=compaction.kept)
        if compaction
        else None,
    )
