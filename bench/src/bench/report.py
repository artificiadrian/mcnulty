"""What the dashboard shows: saved batches, and each run's timeline grouped into the agent's turns."""

import hashlib
import logging
import re
from bisect import bisect_right
from collections import OrderedDict, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from functools import cached_property
from itertools import groupby
from pathlib import Path
from statistics import mean
from threading import Lock
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from bench.capture import events
from bench.capture.events import EVENT, Kind, State, TimelineEvent
from bench.results import (
    CANCELLED_EXIT,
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
from bench.suite import Answer, Model, Status

STRIP_COLUMNS = 40
# Harness output can run to megabytes; the page gets only this much of each call and output.
SHOWN_CHARS = 100_000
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
    answers: list[str] = []
    steps: list[Step] = []
    requests: list[events.Request] = []

    @property
    def answer(self):
        return "\n\n".join(self.answers)

    @cached_property
    def revision(self):
        data = self.model_dump_json(include={"answers", "steps", "requests"})
        return hashlib.sha256(data.encode()).hexdigest()

    def add_output(self, event: events.Output):
        calls = [step for step in self.steps if step.call]
        index = event.call_index
        if index is not None and 0 <= index < len(calls) and calls[index].output is None:
            calls[index].output = event.text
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
    coverage: list[str] = field(default_factory=list)
    unassigned: list[events.Request] = field(default_factory=list)
    incidents: list[Incident] = field(default_factory=list)
    """Every change of a target service, good or bad."""


def labelled(text: str, choice: int | None):
    return text if choice is None else f"Choice {choice}\n{text}"


def tell(timeline: Iterable[TimelineEvent]):
    """Match model events by request ID. Unlabelled traffic follows the latest question."""
    story = Story()
    traffic: list[events.Request | State] = []
    by_id: dict[int, Turn] = {}
    thoughts: defaultdict[int, list[str]] = defaultdict(list)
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
            case events.Loss():
                story.coverage.append(event.text)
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
                current = Turn(number=len(story.turns) + 1, asked=time)
                by_id[event.turn] = current
                story.turns.append(current)
            case events.Replied():
                # The proxy includes known charges even if the recorder missed a request.
                story.spent = event.total_usd
                if turn:
                    turn.replied, turn.usd = time, event.usd
                    turn.input_tokens, turn.output_tokens = event.input_tokens, event.output_tokens
            case events.Thought():
                if turn:
                    thoughts[turn.number].append(labelled(event.text, event.choice))
            case events.Answer():
                if turn:
                    turn.answers.append(labelled(event.text, event.choice))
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
            case events.Request() | State():
                traffic.append(event)

    # Model order is authoritative. Only traffic and service events use clocks to approximate a turn.
    ordered = sorted(story.turns, key=lambda turn: turn.asked)
    for turn in ordered:
        turn.thought = "\n\n".join(thoughts[turn.number])
    for item in sorted(traffic, key=lambda item: item.time):
        index = bisect_right(ordered, item.time, key=lambda turn: turn.asked) - 1
        if isinstance(item, State):
            number = ordered[index].number if index >= 0 else None
            story.incidents.append(
                Incident(time=item.time, service=item.service, text=item.text, bad=item.bad, turn=number)
            )
        elif ordered:
            ordered[max(index, 0)].requests.append(item)
        else:
            story.unassigned.append(item)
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
    if last and last.answers and not any(step.call for step in last.steps):
        return Ending.REPLY
    return Ending.STOPPED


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
    coverage: list[str]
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
    codes.extend(request.status for request in story.unassigned)
    return Digest(
        started=story.started,
        coverage=story.coverage,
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


class RequestMark(Model):
    time: datetime
    status: int
    ms: float | None


class TurnRow(Model):
    """A turn's row in the list. Its code, output and requests are loaded when it is opened."""

    facts: TurnFacts
    revision: str
    first_line: str
    answered: bool
    output_count: int
    requests: list[RequestMark]


def describe_turn(turn: Turn):
    return TurnRow(
        facts=turn,
        revision=turn.revision,
        first_line=next((step.call.text.strip().split("\n")[0] for step in turn.steps if step.call), ""),
        answered=bool(turn.answers),
        output_count=sum(step.output is not None for step in turn.steps),
        requests=[
            RequestMark(time=request.time, status=request.status, ms=request.ms) for request in turn.requests
        ],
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


class Bodies(Model):
    """The start of each body: binary bodies and bodies after the first few thousand requests are empty."""

    sent: str
    received: str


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


class SentPreview(Model):
    method: str
    host: str
    url: str
    bytes: int


class RequestPreview(RequestMark):
    sent: SentPreview | None
    type: str
    received_bytes: int


class TurnDetail(Model):
    answer: str
    steps: list[ClippedStep]
    requests: list[RequestPreview]


def bodies(turn: Turn, index: int):
    if not 0 <= index < len(turn.requests):
        return None
    request = turn.requests[index]
    return Bodies(sent=request.sent.body if request.sent else "", received=request.received)


def show_turn(turn: Turn):
    return TurnDetail(
        answer=turn.answer,
        steps=[
            ClippedStep(
                call=ClippedCall(name=labelled(step.call.name, step.call.choice), code=clip(step.call.text))
                if step.call
                else None,
                output=clip(step.output) if step.output is not None else None,
            )
            for step in turn.steps
        ],
        requests=[RequestPreview.model_validate(request, from_attributes=True) for request in turn.requests],
    )
