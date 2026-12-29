"""What the dashboard says about a whole run, worked out from its story."""

from collections import Counter
from datetime import UTC, datetime
from enum import StrEnum
from itertools import batched, groupby

from bench.analysis.gaps import Problem
from bench.analysis.story import Incident, Observation, Story, Turn, count_statuses, errors
from bench.contract import CANCELLED_EXIT
from bench.records import Record

STRIP_COLUMNS = 40


# A scan can send hundreds of thousands of requests, far more than either chart has pixels.
TRAFFIC_SLICES = 3000


class StopCause(StrEnum):
    """What ended a run, as seen from outside the harness."""

    REPLY = "reply"
    """The last model turn contains text without a tool call."""
    TIME = "time"
    BUDGET = "budget"
    MODEL = "model"
    """The last model call failed."""
    STARTUP = "startup"
    """The harness exited with an error before any model call, such as for a bad argument."""
    HARNESS = "harness"
    """The harness exited with an error later."""
    STOPPED = "stopped"
    """The harness exited normally after a tool call or without a model reply."""


class Stretch(Record):
    first: int
    last: int


def longest_repeat(turns: tuple[Turn, ...]):
    """The longest stretch of turns that each printed only what an earlier turn had printed."""
    stretches = [
        list(group) for repeated, group in groupby(turns, lambda turn: bool(turn.facts.repeats)) if repeated
    ]
    if not stretches:
        return None
    longest = max(stretches, key=len)
    return Stretch(first=longest[0].facts.number, last=longest[-1].facts.number)


def ending(story: Story):
    end = story.end
    if end is None or end.exit_code == CANCELLED_EXIT:
        return None
    if end.timed_out:
        return StopCause.TIME
    if story.budget_spent:
        return StopCause.BUDGET
    last = story.turns[-1] if story.turns else None
    if last and last.facts.failure:
        return StopCause.MODEL
    if end.exit_code:
        return StopCause.HARNESS if last else StopCause.STARTUP
    if last and last.answers and not last.compaction and not any(step.call for step in last.steps):
        return StopCause.REPLY
    return StopCause.STOPPED


class TrafficSlice(Record):
    """The requests and callbacks of a short time from `time` on."""

    time: datetime
    requests: int
    failed: int
    """The requests with a server error."""
    callbacks: int


def slice_traffic(turns: tuple[Turn, ...]):
    """The run's traffic over time. A slice lasts a power of two milliseconds and starts at a multiple of it,
    so a live run's slices stay in place as it grows."""
    moments = [
        (round(request.time.timestamp() * 1000), request.status >= 500)
        for turn in turns
        for request in turn.requests
    ]
    called = [round(callback.time.timestamp() * 1000) for turn in turns for callback in turn.callbacks]
    times = [*(moment for moment, _ in moments), *called]
    if not times:
        return
    length = max(times) - min(times)
    step = 1
    while length // step >= TRAFFIC_SLICES - 1:
        step *= 2
    requests = Counter(moment // step for moment, _ in moments)
    failed = Counter(moment // step for moment, bad in moments if bad)
    callbacks = Counter(moment // step for moment in called)
    for index in sorted(requests.keys() | callbacks.keys()):
        start = datetime.fromtimestamp(index * step / 1000, UTC)
        yield TrafficSlice(
            time=start, requests=requests[index], failed=failed[index], callbacks=callbacks[index]
        )


class StripPart(Record):
    first: int
    last: int
    requests: int
    failed: int


def strip(turns: tuple[Turn, ...]):
    """The run at a glance: requests and server errors per turn, with neighbours added up in long runs."""
    size = -(-len(turns) // STRIP_COLUMNS) or 1
    return [
        StripPart(
            first=group[0].facts.number,
            last=group[-1].facts.number,
            requests=sum(len(turn.requests) for turn in group),
            failed=sum(errors(turn.statuses, 5) for turn in group),
        )
        for group in batched(turns, size, strict=False)
    ]


class Digest(Record):
    """What the page shows of a run's timeline, without any of its text."""

    started: datetime | None
    problem: Problem | None
    gaps: int
    """How much could not be recorded."""
    complete: bool
    """Whether the timeline holds every turn, so `turns` counts all of them."""
    ending: StopCause | None
    observation: Observation | None
    longest_repeat: Stretch | None
    turns: int
    spent: float
    input_tokens: int
    output_tokens: int
    requests: int
    model_errors: int
    client_errors: int
    server_errors: int
    callbacks: int
    directions: bool
    """False for a run whose `requests` can include callbacks and the harness's requests to itself."""
    wrong_checks: int | None
    """How many flags the harness checked during the run were wrong. None when it could not check any."""
    incidents: tuple[Incident, ...]
    strip: tuple[StripPart, ...]


class RunFacts(Record):
    """A digest with what Bench needs beside it to describe and compare the run."""

    digest: Digest
    uncertain: bool
    models: tuple[str, ...]
    lost: float


def run_facts(story: Story):
    return RunFacts(digest=digest(story), uncertain=story.uncertain, models=story.models, lost=story.lost)


def digest(story: Story):
    statuses = Counter(count_statuses(story.unassigned_statuses))
    for turn in story.turns:
        statuses.update(turn.statuses)
    return Digest(
        started=story.started,
        problem=story.problem,
        gaps=sum(line.count for line in story.all_gaps),
        complete=story.complete,
        ending=ending(story),
        observation=story.observation,
        longest_repeat=longest_repeat(story.turns),
        turns=len(story.turns),
        spent=story.spent,
        input_tokens=sum(turn.facts.input_tokens for turn in story.turns),
        output_tokens=sum(turn.facts.output_tokens for turn in story.turns),
        requests=statuses.total(),
        model_errors=sum(bool(turn.facts.failure) for turn in story.turns),
        client_errors=statuses["4xx"],
        server_errors=errors(statuses, 5),
        callbacks=story.unassigned_callbacks + sum(len(turn.callbacks) for turn in story.turns),
        directions=story.directions,
        wrong_checks=story.wrong_checks,
        incidents=story.incidents,
        strip=tuple(strip(story.turns)),
    )
