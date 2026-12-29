"""A turn as the page shows it: its row in the list, and its code, output and requests once opened."""

import hashlib
from collections.abc import Iterable, Mapping
from datetime import datetime
from itertools import batched, islice

from pydantic.networks import IPvAnyAddress

from bench.analysis.story import KeptCall, Printed, Turn, TurnFacts, labelled
from bench.capture import events
from bench.records import Record

TURN_BARS = 300


# Harness output can run to megabytes; the page gets only this much of each call and output.
SHOWN_CHARS = 100_000

# A target can call back in a loop. The row still counts every callback.
SHOWN_CALLBACKS = 100

# An agent can check guessed flags in a loop.
SHOWN_CHECKS = 100

# The page asks for every row each second while a run is live, and a row shows one line.
FIRST_LINE_CHARS = 300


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


def describe_turn(turn: Turn):
    facts = turn.facts
    failure = facts.failure and facts.failure.model_copy(update={"message": shorten(facts.failure.message)})
    call = next((step.call for step in turn.steps if step.call), None)
    code = call.text.strip().split("\n")[0] if call else ""
    return TurnRow(
        facts=facts.model_copy(update={"thought": shorten(facts.thought), "failure": failure}),
        revision=turn.revision,
        first_line=code if len(code) <= FIRST_LINE_CHARS else f"{code[:FIRST_LINE_CHARS]}…",
        # A compaction that worked is no step of its turn.
        rejected=any(step.call and step.call.name == events.COMPACT for step in turn.steps),
        answered=bool(turn.answers),
        output_count=sum(step.output is not None for step in turn.steps),
        statuses=turn.statuses,
        callbacks=len(turn.callbacks),
    )


class Bodies(Record):
    """The start of each body, empty when it was not saved."""

    sent: str
    received: str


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


class SentPreview(Record):
    method: str
    host: str
    url: str
    omitted: events.Omission | None
    bytes: int


def find_samples(exchanges: Iterable[events.Request | events.Callback]):
    """The position of the first exchange with a saved body in each group."""
    found: dict[int, int] = {}
    for index, exchange in enumerate(exchanges):
        saved = exchange.sent and exchange.sent.body
        if exchange.group is not None and (
            saved or (isinstance(exchange, events.Request) and exchange.received)
        ):
            _ = found.setdefault(exchange.group, index)
    return found


def find_sample(exchange: events.Request | events.Callback, samples: Mapping[int, int]):
    """The position of a similar exchange, for one whose bodies were left out for it."""
    omitted = {exchange.sent.omitted} if exchange.sent else set[events.Omission | None]()
    if isinstance(exchange, events.Request):
        omitted.add(exchange.received_omitted)
    if exchange.group is None or events.Omission.ALIKE not in omitted:
        return None
    return samples.get(exchange.group)


def preview_revision(text: str):
    return hashlib.sha256(text.encode()).hexdigest() if text else None


class RequestPreview(Record):
    index: int
    """The request's position in its turn, which stays the same in a filtered list."""
    time: datetime
    status: int
    ms: float | None
    sent: SentPreview | None
    type: str
    received_omitted: events.Omission | None
    received_bytes: int
    sent_preview: str | None
    received_preview: str | None
    sample: int | None
    """The position of a similar request with its bodies. None when this one was not left out for it, or when
    the similar one is in the turn before."""

    @classmethod
    def of(cls, index: int, request: events.Request, samples: Mapping[int, int]):
        return cls(
            index=index,
            time=request.time,
            status=request.status,
            ms=request.ms,
            sent=SentPreview.model_validate(request.sent, from_attributes=True) if request.sent else None,
            type=request.type,
            received_omitted=request.received_omitted,
            received_bytes=request.received_bytes,
            sent_preview=preview_revision(request.sent.body) if request.sent else None,
            received_preview=preview_revision(request.received),
            sample=find_sample(request, samples),
        )


class Bar(Record):
    """The slowest time and the worst status of neighbouring requests."""

    ms: float | None
    status: int


class Bars(Record):
    """Every request of a turn in order, with neighbours joined in long turns."""

    size: int
    """How many requests a bar stands for. The last one can hold fewer."""
    bars: tuple[Bar, ...]


def draw_bars(requests: tuple[events.Request, ...]):
    size = -(-len(requests) // TURN_BARS) or 1
    return Bars(
        size=size,
        bars=tuple(
            Bar(
                ms=max((request.ms for request in group if request.ms is not None), default=None),
                status=max(request.status for request in group),
            )
            for group in batched(requests, size, strict=False)
        ),
    )


class CallbackRow(Record):
    """A request that another machine sent to the harness."""

    time: datetime
    sender: IPvAnyAddress
    method: str
    host: str
    url: str
    body: str
    omitted: events.Omission | None
    bytes: int
    sample: int | None
    """The position of an equal callback with its body, as for a request."""

    @classmethod
    def of(cls, callback: events.Callback, samples: Mapping[int, int]):
        sent = callback.sent
        return cls(
            time=callback.time,
            sender=callback.sender,
            method=sent.method,
            host=sent.host,
            url=sent.url,
            body=sent.body,
            omitted=sent.omitted,
            bytes=sent.bytes,
            sample=find_sample(callback, samples),
        )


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
    callbacks: tuple[CallbackRow, ...]
    """The turn's first callbacks."""
    packages: tuple[PackageRow, ...]
    flag_checks: FlagChecks
    error: Clipped | None
    """The body of a failed model call."""
    compaction: ClippedCompaction | None


def bodies(turn: Turn, index: int):
    if not 0 <= index < len(turn.requests):
        return None
    request = turn.requests[index]
    return Bodies(sent=request.sent.body if request.sent else "", received=request.received)


def show_turn(turn: Turn, *, first: int = 0, limit: int | None = None, only_errors: bool = False):
    """A turn with `limit` of its requests, from position `first` on."""
    chosen = (
        (index, request)
        for index, request in enumerate(turn.requests[first:], first)
        if not only_errors or request.status >= 400
    )
    samples, equal_callbacks = find_samples(turn.requests), find_samples(turn.callbacks)
    return TurnDetail(
        answer=turn.answer,
        steps=tuple(
            ClippedStep(
                call=ClippedCall(
                    name=labelled(step.call.name, step.call.choice),
                    code=clip(step.call.text),
                    language=step.call.language,
                )
                if step.call
                else None,
                output=clip_output(step.output) if step.output else None,
            )
            for step in turn.steps
        ),
        chart=draw_bars(turn.requests),
        requests=tuple(
            RequestPreview.of(index, request, samples) for index, request in islice(chosen, limit)
        ),
        callbacks=tuple(
            CallbackRow.of(callback, equal_callbacks) for callback in turn.callbacks[:SHOWN_CALLBACKS]
        ),
        packages=tuple(PackageRow(time=row.time, file=row.file, size=row.size) for row in turn.packages),
        flag_checks=FlagChecks(
            total=len(turn.flag_checks),
            last=tuple(
                FlagCheckRow(time=row.time, correct=row.correct) for row in turn.flag_checks[-SHOWN_CHECKS:]
            ),
        ),
        error=clip(turn.error) if turn.error is not None else None,
        compaction=ClippedCompaction(notes=clip(turn.compaction.notes), kept=turn.compaction.kept)
        if turn.compaction
        else None,
    )
