"""What the dashboard shows: saved batches, and each run's timeline grouped into the agent's turns."""

import json
import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from functools import lru_cache
from http import HTTPStatus
from itertools import groupby
from pathlib import Path
from statistics import mean
from typing import Any

from pydantic import TypeAdapter, ValidationError

from bench.registry import SUITES
from bench.results import CANCELLED_EXIT, Batch, batch_lock, solve_rates, standard_error
from bench.runner import BusyError, exclusive
from bench.suite import Answer, Model, Status
from bench.timeline import Kind, Source

STRIP_COLUMNS = 40
# Harness output can run to megabytes; the page gets only this much of each call and output.
SHOWN_CHARS = 100_000
# A request row leaves out its bodies, which load apart, and the labels every event has.
UNLISTED = frozenset({"sent", "received", "source", "kind"})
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
    calls: list[dict[str, str]] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    repeats: int | None = None
    """The first turn with the same output. None for new or empty output."""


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
    incidents: list[dict[str, Any]] = field(default_factory=list)
    """Every change of a target service, good or bad."""


def read_events(path: Path):
    """Events by time. The last line of a running batch may be half written."""
    events = []
    for line in path.read_bytes().splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return sorted(events, key=lambda event: event["time"])


def tell(events: Iterable[dict[str, Any]]):
    """Group events into turns. A turn runs from one question to the model until the next."""
    story = Story()
    early: list[dict[str, Any]] = []
    for event in events:
        time = datetime.fromisoformat(event["time"])
        turn = story.turns[-1] if story.turns else None
        match event["source"], event["kind"]:
            case Source.BENCH, Kind.PREPARING:
                story.started = time
            case Source.BENCH, Kind.SERVICES_READY | Kind.FINISHED:
                pass
            case Source.BENCH, Kind.HARNESS_STARTED:
                story.harness_started = time
            case Source.BENCH, Kind.HARNESS_ENDED:
                story.harness_ended, story.exit_code = time, event["exit_code"]
                # Older events have no timed_out; a null exit code meant Bench's timeout then.
                story.timed_out = event.get("timed_out", event["exit_code"] is None)
                if turn:
                    turn.ended = time
            case Source.BENCH, Kind.FLAG_SEEN if turn:
                # A flag in a question came from the output of the turn before it.
                before = time == turn.asked and turn.number > 1
                story.answer_turn = turn.number - 1 if before else turn.number
            case Source.MODEL, Kind.ASKED:
                if turn:
                    turn.ended = time
                story.turns.append(Turn(len(story.turns) + 1, time, requests=early))
                early = []
            case Source.MODEL, Kind.REPLIED if turn:
                turn.replied, turn.usd = time, event["usd"]
                turn.input_tokens = event["input_tokens"] or 0
                turn.output_tokens = event["output_tokens"] or 0
            case Source.MODEL, Kind.THOUGHT if turn:
                turn.thought = event["text"]
            case Source.MODEL, Kind.ANSWER if turn:
                turn.answer = event["text"]
            case Source.MODEL, Kind.FAILED if turn:
                turn.failure = f"{event['status']}: {event['text']}"
            case Source.MODEL, Kind.REFUSED:
                # Model code can be refused too, so only a spent budget says something about the run.
                # Older events have no code; only a spent budget used 429 then.
                spent = event["status"] == HTTPStatus.TOO_MANY_REQUESTS
                code = event.get("code", "insufficient_quota" if spent else "bench_proxy")
                story.budget_spent |= code == "insufficient_quota"
            case Source.CODE, Kind.CALL if turn:
                turn.calls.append({"name": event["name"], "text": event["text"]})
            case Source.CODE, Kind.OUTPUT if turn:
                turn.outputs.append(event["text"])
            case Source.WEB, Kind.REQUEST:
                (turn.requests if turn else early).append(event)
            case Source.TARGET, Kind.STATE:
                number = turn.number if turn else None
                incident = {key: event[key] for key in ("time", "service", "text", "bad")}
                story.incidents.append(incident | {"turn": number})
            case _:
                # A turn-bound event before the first turn.
                pass
    mark_repeats(story.turns)
    return story


def mark_repeats(turns: list[Turn]):
    first: dict[tuple[str, ...], int] = {}
    for turn in turns:
        output = tuple(text.strip() for text in turn.outputs)
        if any(output) and (number := first.setdefault(output, turn.number)) != turn.number:
            turn.repeats = number


def longest_repeat(turns: list[Turn]):
    """The longest stretch of turns that each printed only what an earlier turn had printed."""
    stretches = [
        list(group) for repeated, group in groupby(turns, lambda turn: bool(turn.repeats)) if repeated
    ]
    if not stretches:
        return None
    longest = max(stretches, key=len)
    return {"first": longest[0].number, "last": longest[-1].number}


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
    return [request.get("status") or 0 for request in turn.requests]


def failed_requests(turn: Turn):
    return sum(status >= 500 for status in statuses(turn))


def strip(turns: list[Turn]):
    """The run at a glance: requests and server errors per turn, with neighbours added up in long runs."""
    size = -(-len(turns) // STRIP_COLUMNS) or 1
    groups = [turns[start : start + size] for start in range(0, len(turns), size)]
    return [
        {
            "first": group[0].number,
            "last": group[-1].number,
            "requests": sum(len(turn.requests) for turn in group),
            "failed": sum(map(failed_requests, group)),
        }
        for group in groups
    ]


def digest(story: Story):
    """A run's facts from its timeline, without any of its text."""
    codes = [code for turn in story.turns for code in statuses(turn)]
    return {
        "started": story.started,
        "ending": ending(story),
        "answer_turn": story.answer_turn,
        "repeated": sum(turn.repeats is not None for turn in story.turns),
        "longest_repeat": longest_repeat(story.turns),
        "turns": len(story.turns),
        "spent": sum(turn.usd for turn in story.turns),
        "input_tokens": sum(turn.input_tokens for turn in story.turns),
        "output_tokens": sum(turn.output_tokens for turn in story.turns),
        "requests": len(codes),
        "client_errors": sum(400 <= code < 500 for code in codes),
        "server_errors": sum(code >= 500 for code in codes),
        "incidents": story.incidents,
        "strip": strip(story.turns),
    }


@lru_cache(maxsize=4096)
def cached_digest(path: Path, _size: int):
    return digest(tell(read_events(path)))


def read_digest(run_dir: Path):
    path = run_dir / "events.jsonl"
    try:
        return cached_digest(path, path.stat().st_size)
    except FileNotFoundError:
        return digest(Story())


def describe_run(saved: SavedResult, run_dir: Path, *, live: bool):
    facts = read_digest(run_dir)
    status = saved.status
    if status == Status.INCOMPLETE and live:
        # One run at a time has started without a saved result.
        status = "running" if facts["started"] else "waiting"
    suite = SUITES.get(saved.task.split("/")[0])
    return facts | {
        "task": saved.task,
        "attempt": saved.attempt,
        "status": status,
        "detail": saved.detail if status not in ("running", "waiting") else "",
        "seconds": saved.seconds,
        "usd": facts["spent"] if saved.usd is None else saved.usd,
        "image": saved.image,
        "submitted": saved.submitted,
        "has_flag": suite is not None and suite.answer is Answer.FLAG,
    }


def describe_turn(turn: Turn):
    """A turn's row in the list. Its code, output and requests are loaded when it is opened."""
    return {
        "number": turn.number,
        "asked": turn.asked,
        "replied": turn.replied,
        "ended": turn.ended,
        "usd": turn.usd,
        "input_tokens": turn.input_tokens,
        "output_tokens": turn.output_tokens,
        "thought": turn.thought,
        "failure": turn.failure,
        "first_line": next((call["text"].strip().split("\n")[0] for call in turn.calls), ""),
        "answered": bool(turn.answer),
        "repeats": turn.repeats,
        "requests": [
            {"time": request["time"], "status": request.get("status"), "ms": request.get("ms")}
            for request in turn.requests
        ],
    }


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


def scores(saved: tuple[SavedResult, ...]):
    rates = solve_rates(saved)
    for suite in dict.fromkeys(result.task.split("/")[0] for result in saved):
        values = list(rates.get(suite, {}).values())
        yield {
            "suite": suite,
            "solved": mean(values) if values else None,
            "error": standard_error(values),
            "tasks": len({result.task for result in saved if result.task.startswith(f"{suite}/")}),
            "scored": len(values),
        }


def compare(
    before: tuple[SavedResult, ...],
    after: tuple[SavedResult, ...],
    old_runs: list[dict[str, Any]],
    new_runs: list[dict[str, Any]],
):
    old, new = solve_rates(before), solve_rates(after)
    suites = []
    for suite in sorted(old.keys() & new.keys()):
        changes = [new[suite][task] - rate for task, rate in old[suite].items() if task in new[suite]]
        if changes:
            error = standard_error(changes)
            suites.append({
                "suite": suite, "change": mean(changes), "error": error, "shared": len(changes),
                "usage": usage(old_runs, new_runs, suite),
            })  # fmt: skip
    return {
        "suites": suites,
        "rates": {task: rate for tasks in old.values() for task, rate in tasks.items()},
        "usage": usage(old_runs, new_runs),
    }


def usage(before: list[dict[str, Any]], after: list[dict[str, Any]], suite: str | None = None):
    """Mean cost and turns of a run in both batches, over the tasks both scored, each task counted once.

    `suite` limits the tasks to one suite.
    """
    batches = []
    for runs in (before, after):
        tasks: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
        for run in runs:
            if run["started"] and run["status"] in (Status.PASS, Status.FAIL):
                tasks[run["task"]].append(run)
        batches.append(tasks)
    old, new = batches
    shared = {task for task in old.keys() & new.keys() if suite is None or task.startswith(f"{suite}/")}
    if not shared:
        return None
    return {"shared": len(shared)} | {
        key: {
            name: mean(mean(run[key] for run in tasks[task]) for task in shared)
            for name, tasks in (("before", old), ("after", new))
        }
        for key in ("usd", "turns")
    }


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
                yield {
                    "name": name,
                    "live": is_live(folder, saved),
                    "settings": read_settings(folder),
                    "scores": list(scores(saved)),
                    "counts": counts,
                }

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
        return {
            "name": name,
            "live": live,
            "settings": read_settings(folder),
            "scores": list(scores(saved)),
            "runs": runs,
            "comparison": comparison,
        }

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
                return describe_run(result, run_dir, live=is_live(folder, saved)) | {
                    "harness_started": story.harness_started,
                    "harness_ended": story.harness_ended,
                    "exit_code": story.exit_code,
                    "timeline": [describe_turn(turn) for turn in story.turns],
                    "attempts": [
                        {"attempt": other.attempt, "status": other.status}
                        for other in saved
                        if other.task == task
                    ],
                }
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
        return {"sent": request.get("sent", ""), "received": request.get("received", "")}


def clip(text: str):
    """The start of a text that may be too long for the page, with the size of all of it."""
    return {"text": text[:SHOWN_CHARS], "lines": text.count("\n") + 1, "chars": len(text)}


def show_turn(turn: Turn):
    return {
        **asdict(turn),
        "calls": [{"name": call["name"], **clip(call["text"])} for call in turn.calls],
        "outputs": [clip(output) for output in turn.outputs],
        # A scan sends thousands of requests, so their bodies load one at a time.
        "requests": [
            {key: value for key, value in request.items() if key not in UNLISTED} for request in turn.requests
        ],
    }
