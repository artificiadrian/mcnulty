"""Tells whether an earlier timeline and its SQLite file tell the same story."""

import hashlib
from collections.abc import Iterable, Iterator
from datetime import datetime
from enum import StrEnum
from itertools import zip_longest
from typing import NamedTuple

from pydantic import BaseModel, TypeAdapter

from bench.analysis import story as new_story
from bench.analysis.database import Database, to_milliseconds
from bench.analysis.exchanges import CallbackRow, read_callbacks
from bench.analysis.opened import (
    IN_TURN,
    Opened,
    open_turn,
    read_answer,
    read_compaction,
    read_error,
    read_steps,
)
from bench.analysis.printed import Printed
from bench.conversion import old_events, old_story

PARTS: TypeAdapter[tuple[object, ...]] = TypeAdapter(tuple[object, ...])


def plain(value: object) -> object:
    """The same for records of either format. Times are in milliseconds, as SQLite holds them."""
    if isinstance(value, BaseModel):
        fields: dict[str, object] = dict(value)
        return {name: plain(part) for name, part in fields.items()}
    if isinstance(value, datetime):
        return to_milliseconds(value)
    return tuple(map(plain, PARTS.validate_python(value))) if isinstance(value, tuple) else value


type Described = dict[str, object]
"""What a run or a turn says, by the name of the part."""
NOTHING: Described = {}


class ExchangeRow(NamedTuple):
    """All that either format holds of a request, except for its group."""

    time: int
    status: int
    ms: float | None
    type: str
    method: str | None
    host: str | None
    url: str | None
    sent: str | None
    sent_omitted: str | None
    sent_bytes: int | None
    received: str
    received_omitted: str | None
    received_bytes: int


def old_exchange(request: old_events.Request):
    sent = request.sent
    return ExchangeRow(
        time=to_milliseconds(request.time),
        status=request.status,
        ms=request.ms,
        type=request.type,
        method=sent and sent.method,
        host=sent and sent.host,
        url=sent and sent.url,
        sent=sent and sent.body,
        sent_omitted=sent and sent.omitted,
        sent_bytes=sent and sent.bytes,
        received=request.received,
        received_omitted=request.received_omitted,
        received_bytes=request.received_bytes,
    )


def fingerprint(row: ExchangeRow):
    parts = (part.value if isinstance(part, StrEnum) else part for part in row)
    return hashlib.blake2b(repr(tuple(parts)).encode(), digest_size=16).digest()


EXCHANGES = f"""
    SELECT r.time, g.status, r.ms, g.type, g.method, g.host, r.url,
           iif(r.url IS NULL, NULL, ifnull(r.sent, '')), r.sent_omitted, r.sent_bytes,
           ifnull(r.received, ''), r.received_omitted, r.received_bytes
    FROM request r CROSS JOIN exchange_group g ON g.id = r."group"
    WHERE r.id IN (SELECT id FROM request WHERE {IN_TURN}) ORDER BY r.time, r.id
"""  # noqa: S608


def join(prints: Iterable[bytes]):
    """A short form of many requests, because a turn can have more than a million."""
    whole = hashlib.sha256()
    for part in prints:
        whole.update(part)
    return whole.hexdigest()


def describe_output(output: Printed | old_story.Printed | None):
    return [output.text, output.call, output.exit] if output else None


def describe_old(story: old_story.Story) -> Iterator[Described]:
    """The run, then each of its turns."""
    yield head(story, dict(old_story.count_statuses(story.unassigned_statuses)))
    for turn in story.turns:
        calls = [step.call for step in turn.steps if step.call]
        yield {
            "facts": plain(turn.facts),
            "code": calls[0].text.strip().split("\n")[0] if calls else "",
            "rejected": any(call.name == old_events.COMPACT for call in calls),
            "outputs": sum(step.output is not None for step in turn.steps),
            "statuses": dict(turn.statuses),
            "steps": [
                [
                    [call.choice, call.name, call.text, call.language and call.language.value]
                    if (call := step.call)
                    else None,
                    describe_output(step.output),
                ]
                for step in turn.steps
            ],
            "answer": turn.answer,
            "error": turn.error,
            "compaction": plain(turn.compaction),
            "requests": join(request.fingerprint for request in turn.requests),
            "callbacks": [describe_old_callback(callback) for callback in turn.callbacks],
            "packages": [[to_milliseconds(row.time), row.file, row.size] for row in turn.packages],
            "flag_checks": [[to_milliseconds(row.time), row.correct] for row in turn.flag_checks],
        }


def describe_old_callback(callback: old_events.Callback):
    sent = callback.sent
    return [
        to_milliseconds(callback.time), str(callback.sender), sent.method, sent.host, sent.url, sent.body,
        sent.omitted and sent.omitted.value, sent.bytes,
    ]  # fmt: skip


def describe_callback(row: CallbackRow):
    return [
        to_milliseconds(row.time), row.sender, row.method, row.host, row.url, row.body or "",
        row.omitted and row.omitted.value, row.bytes,
    ]  # fmt: skip


def head(story: old_story.Story | new_story.Story, unassigned: dict[str, int]) -> Described:
    end = story.end
    return {
        "started": plain(story.started),
        "harness_started": plain(story.harness_started),
        "directions": story.directions,
        "wrong_checks": story.wrong_checks,
        "end": [plain(end.time), end.exit_code, end.timed_out] if end else None,
        "budget_spent": story.budget_spent,
        "spent": story.spent,
        "lost": story.lost,
        "uncertain": story.uncertain,
        "observation": plain(story.observation),
        "models": plain(story.models),
        "turns": len(story.turns),
        "problem": plain(story.problem),
        "gaps": plain(story.gaps),
        "unassigned_statuses": unassigned,
        "unassigned_callbacks": story.unassigned_callbacks,
        "incidents": plain(story.incidents),
    }


def describe_new(database: Database, story: new_story.Story) -> Iterator[Described]:
    yield head(story, dict(story.unassigned_statuses))
    for told in story.turns:
        turn = open_turn(database, told.facts.number, told.revision)
        if turn is None:
            return
        yield {
            "facts": plain(told.facts),
            "code": told.code,
            "rejected": told.rejected,
            "outputs": told.output_count,
            "statuses": dict(told.statuses),
            **describe_opened(database, turn),
        }


class PackageRow(NamedTuple):
    time: int
    file: str
    size: int


class CheckRow(NamedTuple):
    time: int
    correct: bool


PACKAGES = f"SELECT time, file, bytes FROM package WHERE {IN_TURN} ORDER BY time, id"  # noqa: S608
CHECKS = f"SELECT time, correct FROM flag_check WHERE {IN_TURN} ORDER BY time, id"  # noqa: S608


def describe_opened(database: Database, turn: Opened) -> Described:
    compaction = read_compaction(database, turn)
    return {
        "steps": [
            [
                [call.choice, call.name, call.text, call.language and call.language.value]
                if (call := step.call)
                else None,
                describe_output(step.output),
            ]
            for step in read_steps(database, turn)
        ],
        "answer": read_answer(database, turn),
        "error": read_error(database, turn),
        "compaction": {"notes": compaction.notes, "kept": plain(compaction.kept)} if compaction else None,
        "requests": join(map(fingerprint, database.rows(ExchangeRow, EXCHANGES, *turn.scope))),
        "callbacks": [describe_callback(row) for row in read_callbacks(database, turn)],
        "packages": [list(row) for row in database.rows(PackageRow, PACKAGES, *turn.scope)],
        "flag_checks": [list(row) for row in database.rows(CheckRow, CHECKS, *turn.scope)],
    }


def differences(old: Iterable[Described], new: Iterable[Described]) -> tuple[str, ...]:
    """The names of the parts that differ, without what they hold."""
    found: list[str] = []
    for number, (before, after) in enumerate(zip_longest(old, new, fillvalue=NOTHING)):
        place = f"turn {number} " if number else ""
        found += [f"{place}{name}" for name, value in before.items() if after.get(name) != value]
    return tuple(found)
