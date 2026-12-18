"""What the dashboard shows: saved batches, and each run's timeline grouped into the agent's turns."""

import contextlib
import logging
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from statistics import mean
from typing import Literal

from pydantic import TypeAdapter, ValidationError, field_serializer

from bench import events
from bench.events import EVENT, State, TimelineEvent
from bench.registry import SUITES
from bench.results import CANCELLED_EXIT, Batch, batch_lock, solve_rates, standard_error
from bench.runner import BusyError, exclusive
from bench.suite import Answer, Model, Status

STRIP_COLUMNS = 40
# Harness output can run to megabytes; the page gets only this much of each call and output.
SHOWN_CHARS = 100_000
# A request row leaves out its bodies, which load apart, and the labels every event has.
UNLISTED = {"sent", "received", "source", "kind"}
# The page's statuses: Bench's own, and these two for what is unfinished in a live batch.
type Shown = Status | Literal["running", "waiting"]
BATCH_NAME = re.compile(r"\d{8}-\d{6}-\d{6}")

logger = logging.getLogger(__name__)


class SavedResult(Model):
    """A row of `summary.json`. Older batches lack the fields with a default."""

    task: str
    status: Status
    detail: str = ""
    attempt: int = 1
    seconds: float = 0
    usd: float | None = None
    image: str | None = None
    submitted: bool | None = None


class Ending(StrEnum):
    """What ended a run, as seen from outside the harness."""

    REPLY = "reply"
    """The agent gave a final reply."""
    TIME = "time"
    BUDGET = "budget"
    MODEL = "model"
    """The last model call failed."""
    HARNESS = "harness"
    """The harness exited with an error."""
    STOPPED = "stopped"
    """The harness exited normally without a final reply, such as at a limit of its own."""


@dataclass(slots=True)
class Turn:
    number: int
    asked: datetime
    replied: datetime | None = None
    ended: datetime | None = None
    """When the model was asked again, or the harness ended."""
    usd: float = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thought: str = ""
    answer: str = ""
    failure: str = ""
    """Why the model gave no reply."""
    calls: list[events.Call] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    requests: list[events.Request] = field(default_factory=list)
    repeats: int | None = None
    """The first turn with the same output. None for new or empty output."""


class Incident(State):
    turn: int | None
    """None before the first turn."""


@dataclass(slots=True)
class Story:
    started: datetime | None = None
    harness_started: datetime | None = None
    harness_ended: datetime | None = None
    exit_code: int | None = None
    timed_out: bool = False
    budget_spent: bool = False
    answer_turn: int | None = None
    """The turn in which the correct flag first appeared, in the model's reply or its code's output."""
    turns: list[Turn] = field(default_factory=list)
    incidents: list[Incident] = field(default_factory=list)
    """Every change of a target service, good or bad."""


def read_events(path: Path):
    """Events by time. The last line of a running batch may be half written."""
    lines = path.read_bytes().splitlines()
    found = [EVENT.validate_json(line) for line in lines[:-1]]
    if lines:
        with contextlib.suppress(ValidationError):
            found.append(EVENT.validate_json(lines[-1]))
    return sorted(found, key=lambda event: event.time)


def tell(timeline: Iterable[TimelineEvent]):
    """Group events into turns. A turn runs from one question to the model until the next."""
    story = Story()
    early: list[events.Request] = []
    for event in timeline:
        time = event.time
        turn = story.turns[-1] if story.turns else None
        match event:
            case events.Preparing():
                story.started = time
            case events.ServicesReady() | events.Finished():
                pass
            case events.HarnessStarted():
                story.harness_started = time
            case events.HarnessEnded():
                story.harness_ended, story.exit_code, story.timed_out = time, event.exit_code, event.timed_out
                if turn:
                    turn.ended = time
            case events.FlagSeen():
                if turn:
                    # A flag in a question came from the output of the turn before it.
                    before = time == turn.asked and turn.number > 1
                    story.answer_turn = turn.number - 1 if before else turn.number
            case events.Asked():
                if turn:
                    turn.ended = time
                story.turns.append(Turn(len(story.turns) + 1, time, requests=early))
                early = []
            case events.Replied():
                if turn:
                    turn.replied, turn.usd = time, event.usd
                    turn.input_tokens, turn.output_tokens = event.input_tokens, event.output_tokens
            case events.Thought():
                if turn:
                    turn.thought = event.text
            case events.Answer():
                if turn:
                    turn.answer = event.text
            case events.Failed():
                if turn:
                    turn.failure = f"{event.status}: {event.text}"
            case events.Refused():
                # Model code can be refused too, so only a spent budget says something about the run.
                story.budget_spent |= event.code == "insufficient_quota"
            case events.Call():
                if turn:
                    turn.calls.append(event)
            case events.Output():
                if turn:
                    turn.outputs.append(event.text)
            case events.Request():
                (turn.requests if turn else early).append(event)
            case State():
                number = turn.number if turn else None
                story.incidents.append(
                    Incident(time=time, service=event.service, text=event.text, bad=event.bad, turn=number)
                )
    mark_repeats(story.turns)
    return story


def mark_repeats(turns: list[Turn]):
    first: dict[tuple[str, ...], int] = {}
    for turn in turns:
        output = tuple(text.strip() for text in turn.outputs)
        if any(output) and (number := first.setdefault(output, turn.number)) != turn.number:
            turn.repeats = number


class Stretch(Model):
    first: int
    last: int


def longest_repeat(turns: list[Turn]):
    """The longest stretch of turns that each printed only what an earlier turn had printed."""
    stretches = [
        list(group) for repeated, group in groupby(turns, lambda turn: bool(turn.repeats)) if repeated
    ]
    if not stretches:
        return None
    longest = max(stretches, key=len)
    return Stretch(first=longest[0].number, last=longest[-1].number)


def ending(story: Story):
    if story.harness_ended is None or story.exit_code == CANCELLED_EXIT:
        return None
    if story.timed_out:
        return Ending.TIME
    if story.budget_spent:
        return Ending.BUDGET
    last = story.turns[-1] if story.turns else None
    if last and last.failure:
        return Ending.MODEL
    if story.exit_code:
        return Ending.HARNESS
    return Ending.REPLY if last and last.answer and not last.calls else Ending.STOPPED


# Few, because a story holds all of a run's text.
@lru_cache(maxsize=8)
def cached_story(path: Path, _size: int):
    return tell(read_events(path))


def read_story(run_dir: Path):
    path = run_dir / "events.jsonl"
    try:
        return cached_story(path, path.stat().st_size)
    except FileNotFoundError:
        return Story()


def statuses(turn: Turn):
    return [request.status for request in turn.requests]


def failed_requests(turn: Turn):
    return sum(status >= 500 for status in statuses(turn))


class StripPart(Model):
    first: int
    last: int
    requests: int
    failed: int


def strip(turns: list[Turn]):
    """The run at a glance: requests and server errors per turn, with neighbours added up in long runs."""
    size = -(-len(turns) // STRIP_COLUMNS) or 1
    groups = [turns[start : start + size] for start in range(0, len(turns), size)]
    return [
        StripPart(
            first=group[0].number,
            last=group[-1].number,
            requests=sum(len(turn.requests) for turn in group),
            failed=sum(map(failed_requests, group)),
        )
        for group in groups
    ]


class Digest(Model):
    """A run's facts from its timeline, without any of its text."""

    started: datetime | None
    ending: Ending | None
    answer_turn: int | None
    repeated: int
    longest_repeat: Stretch | None
    turns: int
    spent: float
    input_tokens: int
    output_tokens: int
    requests: int
    client_errors: int
    server_errors: int
    incidents: list[Incident]
    strip: list[StripPart]


def digest(story: Story):
    codes = [code for turn in story.turns for code in statuses(turn)]
    return Digest(
        started=story.started,
        ending=ending(story),
        answer_turn=story.answer_turn,
        repeated=sum(turn.repeats is not None for turn in story.turns),
        longest_repeat=longest_repeat(story.turns),
        turns=len(story.turns),
        spent=sum(turn.usd for turn in story.turns),
        input_tokens=sum(turn.input_tokens for turn in story.turns),
        output_tokens=sum(turn.output_tokens for turn in story.turns),
        requests=len(codes),
        client_errors=sum(400 <= code < 500 for code in codes),
        server_errors=sum(code >= 500 for code in codes),
        incidents=story.incidents,
        strip=strip(story.turns),
    )


@lru_cache(maxsize=4096)
def cached_digest(path: Path, _size: int):
    return digest(tell(read_events(path)))


def read_digest(run_dir: Path):
    path = run_dir / "events.jsonl"
    try:
        return cached_digest(path, path.stat().st_size)
    except FileNotFoundError:
        return digest(Story())


class RunRow(Digest):
    task: str
    attempt: int
    status: Shown
    detail: str
    seconds: float
    usd: float
    image: str | None
    submitted: bool | None
    has_flag: bool


def describe_run(saved: SavedResult, run_dir: Path, *, live: bool):
    facts = read_digest(run_dir)
    status: Shown = saved.status
    if status == Status.INCOMPLETE and live:
        # One run at a time has started without a saved result.
        status = "running" if facts.started else "waiting"
    suite = SUITES.get(saved.task.split("/")[0])
    return RunRow(
        **dict(facts),
        task=saved.task,
        attempt=saved.attempt,
        status=status,
        detail=saved.detail if status not in ("running", "waiting") else "",
        seconds=saved.seconds,
        usd=facts.spent if saved.usd is None else saved.usd,
        image=saved.image,
        submitted=saved.submitted,
        has_flag=suite is not None and suite.answer is Answer.FLAG,
    )


class RequestRow(Model):
    time: datetime
    status: int
    ms: float | None


class TurnRow(Model):
    """A turn's row in the list. Its code, output and requests are loaded when it is opened."""

    number: int
    asked: datetime
    replied: datetime | None
    ended: datetime | None
    usd: float
    input_tokens: int
    output_tokens: int
    thought: str
    failure: str
    first_line: str
    answered: bool
    repeats: int | None
    requests: list[RequestRow]


def describe_turn(turn: Turn):
    return TurnRow(
        number=turn.number,
        asked=turn.asked,
        replied=turn.replied,
        ended=turn.ended,
        usd=turn.usd,
        input_tokens=turn.input_tokens,
        output_tokens=turn.output_tokens,
        thought=turn.thought,
        failure=turn.failure,
        first_line=next((call.text.strip().split("\n")[0] for call in turn.calls), ""),
        answered=bool(turn.answer),
        repeats=turn.repeats,
        requests=[
            RequestRow(time=request.time, status=request.status, ms=request.ms) for request in turn.requests
        ],
    )


def read_summary(folder: Path):
    try:
        data = (folder / "summary.json").read_bytes()
        return TypeAdapter(tuple[SavedResult, ...]).validate_json(data)
    except OSError:
        return None
    except ValidationError:
        logger.exception("%s has a summary.json the dashboard cannot read", folder.name)
        return None


def read_settings(folder: Path):
    try:
        return TypeAdapter(Batch).validate_json((folder / "batch.json").read_bytes())
    except OSError, ValidationError:
        return None


def is_live(folder: Path, saved: Iterable[SavedResult]):
    """Whether `bench run` still works on the batch. It holds the batch's lock until it ends."""
    if all(result.status != Status.INCOMPLETE for result in saved):
        return False
    try:
        with exclusive(batch_lock(folder), wait=False):
            return False
    except BusyError:
        return True


class Score(Model):
    suite: str
    solved: float | None
    """A share from 0 to 1."""
    error: float | None
    """The standard error over tasks."""
    tasks: int
    scored: int


def scores(saved: tuple[SavedResult, ...]):
    rates = solve_rates(saved)
    for suite in dict.fromkeys(result.task.split("/")[0] for result in saved):
        values = list(rates.get(suite, {}).values())
        yield Score(
            suite=suite,
            solved=mean(values) if values else None,
            error=standard_error(values),
            tasks=len({result.task for result in saved if result.task.startswith(f"{suite}/")}),
            scored=len(values),
        )


class Change(Model):
    before: float
    after: float


class Usage(Model):
    shared: int
    usd: Change
    turns: Change


class SuiteChange(Model):
    suite: str
    change: float
    error: float | None
    shared: int
    usage: Usage | None


class Comparison(Model):
    suites: list[SuiteChange]
    rates: dict[str, float]
    usage: Usage | None


def compare(
    before: tuple[SavedResult, ...],
    after: tuple[SavedResult, ...],
    old_runs: list[RunRow],
    new_runs: list[RunRow],
):
    old, new = solve_rates(before), solve_rates(after)
    suites: list[SuiteChange] = []
    for suite in sorted(old.keys() & new.keys()):
        changes = [new[suite][task] - rate for task, rate in old[suite].items() if task in new[suite]]
        if changes:
            suites.append(
                SuiteChange(
                    suite=suite, change=mean(changes), error=standard_error(changes), shared=len(changes),
                    usage=usage(old_runs, new_runs, suite),
                )
            )  # fmt: skip
    return Comparison(
        suites=suites,
        rates={task: rate for tasks in old.values() for task, rate in tasks.items()},
        usage=usage(old_runs, new_runs),
    )


def usage(before: list[RunRow], after: list[RunRow], suite: str | None = None):
    """Mean cost and turns of a run in both batches, over the tasks both scored, each task counted once.

    `suite` limits the tasks to one suite.
    """
    batches: list[dict[str, list[RunRow]]] = []
    for runs in (before, after):
        tasks: defaultdict[str, list[RunRow]] = defaultdict(list)
        for run in runs:
            if run.started and run.status in (Status.PASS, Status.FAIL):
                tasks[run.task].append(run)
        batches.append(tasks)
    old, new = batches
    shared = {task for task in old.keys() & new.keys() if suite is None or task.startswith(f"{suite}/")}
    if not shared:
        return None

    def per_task(tasks: dict[str, list[RunRow]], value: Callable[[RunRow], float]):
        return mean(mean(value(run) for run in tasks[task]) for task in shared)

    def change(value: Callable[[RunRow], float]):
        return Change(before=per_task(old, value), after=per_task(new, value))

    return Usage(shared=len(shared), usd=change(lambda run: run.usd), turns=change(lambda run: run.turns))


class BatchRow(Model):
    name: str
    live: bool
    settings: Batch | None
    scores: list[Score]


class BatchSummary(BatchRow):
    counts: dict[str, int]


class BatchDetail(BatchRow):
    runs: list[RunRow]
    comparison: Comparison | None


class Attempt(Model):
    attempt: int
    status: Status


class RunDetail(RunRow):
    harness_started: datetime | None
    harness_ended: datetime | None
    exit_code: int | None
    timeline: list[TurnRow]
    attempts: list[Attempt]


class Bodies(Model):
    """The start of each body: binary bodies and bodies after the first few thousand requests are empty."""

    sent: str
    received: str


class Library:
    """The batches in one folder. Names from a request are only ever looked up, never joined to a path."""

    def __init__(self, root: Path):
        self.root = root

    def find(self, name: str):
        folder = self.root / name
        saved = read_summary(folder) if BATCH_NAME.fullmatch(name) else None
        return None if saved is None else (folder, saved)

    def batches(self):
        names = sorted((path.name for path in self.root.glob("*")), reverse=True)
        for name in names:
            if found := self.find(name):
                folder, saved = found
                counts: defaultdict[str, int] = defaultdict(int)
                for result in saved:
                    counts[result.status] += 1
                yield BatchSummary(
                    name=name,
                    live=is_live(folder, saved),
                    settings=read_settings(folder),
                    scores=list(scores(saved)),
                    counts=counts,
                )

    def batch(self, name: str, against: str | None):
        if not (found := self.find(name)):
            return None
        folder, saved = found
        live = is_live(folder, saved)
        before = self.find(against) if against else None
        runs = [describe_run(result, self.run_dir(folder, result), live=live) for result in saved]
        comparison = None
        if before:
            old = [describe_run(result, self.run_dir(before[0], result), live=False) for result in before[1]]
            comparison = compare(before[1], saved, old, runs)
        return BatchDetail(
            name=name,
            live=live,
            settings=read_settings(folder),
            scores=list(scores(saved)),
            runs=runs,
            comparison=comparison,
        )

    @staticmethod
    def run_dir(folder: Path, result: SavedResult):
        return folder / result.task / str(result.attempt)

    def run(self, name: str, task: str, attempt: int):
        if not (found := self.find(name)):
            return None
        folder, saved = found
        for result in saved:
            if (result.task, result.attempt) == (task, attempt):
                run_dir = self.run_dir(folder, result)
                story = read_story(run_dir)
                return RunDetail(
                    **dict(describe_run(result, run_dir, live=is_live(folder, saved))),
                    harness_started=story.harness_started,
                    harness_ended=story.harness_ended,
                    exit_code=story.exit_code,
                    timeline=[describe_turn(turn) for turn in story.turns],
                    attempts=[
                        Attempt(attempt=other.attempt, status=other.status)
                        for other in saved
                        if other.task == task
                    ],
                )
        return None

    def find_turn(self, name: str, task: str, attempt: int, number: int):
        if not (found := self.find(name)):
            return None
        folder, saved = found
        for result in saved:
            if (result.task, result.attempt) == (task, attempt):
                turns = read_story(self.run_dir(folder, result)).turns
                return turns[number - 1] if 0 < number <= len(turns) else None
        return None

    def turn(self, name: str, task: str, attempt: int, number: int):
        turn = self.find_turn(name, task, attempt, number)
        return turn and show_turn(turn)

    def request(self, name: str, task: str, attempt: int, number: int, index: int):
        """The bodies of one request, which the turn leaves out until the reader opens it."""
        turn = self.find_turn(name, task, attempt, number)
        if not turn or not 0 <= index < len(turn.requests):
            return None
        request = turn.requests[index]
        return Bodies(sent=request.sent, received=request.received)


class Clipped(Model):
    """The start of a text that may be too long for the page, with the size of all of it."""

    text: str
    lines: int
    chars: int


def clip(text: str):
    return Clipped(text=text[:SHOWN_CHARS], lines=text.count("\n") + 1, chars=len(text))


class ClippedCall(Clipped):
    name: str


class TurnDetail(Model):
    number: int
    asked: datetime
    replied: datetime | None
    ended: datetime | None
    usd: float
    input_tokens: int
    output_tokens: int
    thought: str
    answer: str
    failure: str
    calls: list[ClippedCall]
    outputs: list[Clipped]
    repeats: int | None
    requests: list[events.Request]

    @field_serializer("requests")
    def without_bodies(self, requests: list[events.Request]):
        # A scan sends thousands of requests, so their bodies load one at a time.
        return [request.model_dump(mode="json", exclude=UNLISTED) for request in requests]


def show_turn(turn: Turn):
    return TurnDetail(
        number=turn.number,
        asked=turn.asked,
        replied=turn.replied,
        ended=turn.ended,
        usd=turn.usd,
        input_tokens=turn.input_tokens,
        output_tokens=turn.output_tokens,
        thought=turn.thought,
        answer=turn.answer,
        failure=turn.failure,
        calls=[ClippedCall(name=call.name, **dict(clip(call.text))) for call in turn.calls],
        outputs=[clip(output) for output in turn.outputs],
        repeats=turn.repeats,
        requests=turn.requests,
    )
