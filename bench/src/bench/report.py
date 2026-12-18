"""What the dashboard shows: saved batches, and each run's timeline grouped into the agent's turns."""

import contextlib
import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from statistics import mean
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter, ValidationError, field_serializer

from bench import events
from bench.events import EVENT, Kind, State, TimelineEvent
from bench.registry import SUITES
from bench.results import (
    CANCELLED_EXIT,
    Batch,
    Difference,
    Result,
    Score,
    TaskScore,
    batch_lock,
    load_summary,
    scores,
)
from bench.runner import BusyError, exclusive
from bench.suite import Answer, Model, Status

STRIP_COLUMNS = 40
# Harness output can run to megabytes; the page gets only this much of each call and output.
SHOWN_CHARS = 100_000
# A request row leaves out its bodies, which load apart, and the kind every event has.
UNLISTED = {"kind": True, "received": True, "sent": {"body"}}
# The page's statuses: Bench's own, and these two for what is unfinished in a live batch.
type Shown = Status | Literal["running", "waiting"]
BATCH_NAME = re.compile(r"\d{8}-\d{6}-\d{6}")

logger = logging.getLogger(__name__)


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


class TurnFacts(BaseModel):
    """What the timeline shows before a turn opens. Mutable, because `tell` fills turns as events come."""

    number: int
    asked: datetime
    replied: datetime | None = None
    ended: datetime | None = None
    """When the model was asked again, or the harness ended."""
    usd: float = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thought: str = ""
    failure: str = ""
    """Why the model gave no reply."""
    repeats: int | None = None
    """The first turn with the same output. None for new or empty output."""


class Step(BaseModel):
    call: events.Call | None = None
    output: str | None = None


class Turn(TurnFacts):
    answer: str = ""
    steps: list[Step] = []
    requests: list[events.Request] = []

    def add_output(self, event: events.Output):
        matching = [step for step in self.steps if step.call and step.call.call_id == event.call_id]
        if len(matching) == 1 and matching[0].output is None:
            matching[0].output = event.text
        else:
            # Keep ambiguous outputs separate. Their arrival order does not identify a call.
            self.steps.append(Step(output=event.text))


class Incident(State):
    kind: Literal[Kind.STATE] = Field(default=Kind.STATE, exclude=True)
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
    spent: float = 0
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
    """Match model events by request ID. Unlabelled traffic follows the latest question."""
    story = Story()
    early: list[events.Request] = []
    by_id: dict[int, Turn] = {}
    for event in timeline:
        time = event.time
        if isinstance(event, events.TurnEvent) and not isinstance(event, events.Asked):
            turn = by_id.get(event.turn)
            if turn and turn.ended and time > turn.ended:
                # A concurrent reply or its output can arrive after the next question.
                turn.ended = time
        else:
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
                    story.answer_turn = turn.number
            case events.Asked():
                if turn:
                    turn.ended = time
                current = Turn(number=len(story.turns) + 1, asked=time, requests=early)
                by_id[event.turn] = current
                story.turns.append(current)
                early = []
            case events.Replied():
                # The proxy includes known charges even if the recorder missed a request.
                story.spent = event.total_usd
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
                    turn.steps.append(Step(call=event))
            case events.Output():
                if turn:
                    turn.add_output(event)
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
        output = tuple(step.output.strip() for step in turn.steps if step.output is not None)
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
    if last and last.answer and not any(step.call for step in last.steps):
        return Ending.REPLY
    return Ending.STOPPED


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
        spent=story.spent,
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
    status: Shown = saved.status
    if status == Status.INCOMPLETE and live:
        # One run at a time has started without a saved result.
        status = "running" if facts.started else "waiting"
    suite = SUITES.get(saved.task.split("/")[0])
    return RunRow(
        facts=facts,
        task=saved.task,
        attempt=saved.attempt,
        status=status,
        detail=saved.detail if status not in ("running", "waiting") else "",
        seconds=saved.seconds,
        usd=facts.spent if status in ("running", "waiting") else saved.usd,
        image=saved.image,
        submitted=saved.submitted,
        has_flag=suite is not None and suite.answer is Answer.FLAG,
    )


class RequestMark(Model):
    time: datetime
    status: int
    ms: float | None


class TurnRow(Model):
    """A turn's row in the list. Its code, output and requests are loaded when it is opened."""

    facts: TurnFacts
    first_line: str
    answered: bool
    output_count: int
    requests: list[RequestMark]


def describe_turn(turn: Turn):
    return TurnRow(
        facts=turn,
        first_line=next((step.call.text.strip().split("\n")[0] for step in turn.steps if step.call), ""),
        answered=bool(turn.answer),
        output_count=sum(step.output is not None for step in turn.steps),
        requests=[
            RequestMark(time=request.time, status=request.status, ms=request.ms) for request in turn.requests
        ],
    )


def read_summary(folder: Path):
    try:
        return load_summary(folder)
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


def is_live(folder: Path, saved: Iterable[Result]):
    """Whether `bench run` still works on the batch. It holds the batch's lock until it ends."""
    if all(result.status != Status.INCOMPLETE for result in saved):
        return False
    try:
        with exclusive(batch_lock(folder), wait=False):
            return False
    except BusyError:
        return True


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
    return run.usd if run.status in (Status.PASS, Status.FAIL) else None


def task_usage(runs: Iterable[RunRow]):
    """Average known charges and turns over graded attempts with a timeline."""
    grouped: defaultdict[str, list[Average]] = defaultdict(list)
    for run in runs:
        if run.facts.started and (usd := graded_cost(run)) is not None:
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
                live = is_live(folder, saved)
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
        folder, saved = found
        live = is_live(folder, saved)
        before = self.find(against) if against else None
        scored = scores(saved, before[1] if before else ())
        runs = list(self.rows(folder, saved, live=live))
        usage = task_usage(runs)
        comparison = None
        if before:
            baseline, results = before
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
            yield describe_run(row, read_digest(self.run_dir(folder, row)), live=live)

    @staticmethod
    def run_dir(folder: Path, result: Result):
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
                    run=describe_run(result, digest(story), live=is_live(folder, saved)),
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
        return Bodies(sent=request.sent.body if request.sent else "", received=request.received)


class Clipped(Model):
    """The start of a text that may be too long for the page, with the size of all of it."""

    text: str
    lines: int
    chars: int


def clip(text: str):
    return Clipped(text=text[:SHOWN_CHARS], lines=text.count("\n") + 1, chars=len(text))


class ClippedCall(Model):
    name: str
    code: Clipped


class ClippedStep(Model):
    call: ClippedCall | None
    output: Clipped | None


class TurnDetail(Model):
    answer: str
    steps: list[ClippedStep]
    requests: list[events.Request]

    @field_serializer("requests")
    def without_bodies(self, requests: list[events.Request]):
        # A scan sends thousands of requests, so their bodies load one at a time.
        return [request.model_dump(mode="json", exclude=UNLISTED) for request in requests]


def show_turn(turn: Turn):
    return TurnDetail(
        answer=turn.answer,
        steps=[
            ClippedStep(
                call=ClippedCall(name=step.call.name, code=clip(step.call.text)) if step.call else None,
                output=clip(step.output) if step.output is not None else None,
            )
            for step in turn.steps
        ],
        requests=turn.requests,
    )
