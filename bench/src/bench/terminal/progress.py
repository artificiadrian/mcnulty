"""What `bench` shows while it works.

The work only puts events into a queue. One thread reads them and does all the writing, so a slow, paused or
closed terminal never holds up a run, and a mistake here cannot end one."""

import logging
import shlex
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import Enum, StrEnum
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic
from typing import assert_never, final

from bench.analysis.delivery import spending
from bench.analysis.text import (
    cost,
    counted,
    describe_ceiling,
    describe_limits,
    describe_scores,
    dollars,
    span,
)
from bench.saved.attempts import Charges, Errored, Evidence, Planned, Result, evidence_of
from bench.saved.batches import Batch
from bench.terminal.output import RUNNER, Console, Mark, Style, clip, relayed_logs
from bench.verdicts import Status

logger = logging.getLogger(__name__)

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
FRAMES = 10
"""Of the spinner, per second."""
REASON_CHARACTERS = 120
"""Shown of the reason of a graded attempt. An error shows all of it, because the user must act on it."""

MARKS = {
    Status.PASS: Mark("✓", "solved", Style.GREEN),
    Status.FAIL: Mark("✗", "failed", Style.RED),
    Status.ERROR: Mark("!", "error", Style.YELLOW),
    Status.CANCELLED: Mark("-", "cancelled", Style.YELLOW),
}


@dataclass(frozen=True, slots=True)
class Working:
    """A step outside an attempt that can take minutes."""

    verb: str
    object: str


@dataclass(frozen=True, slots=True)
class BatchStarted:
    folder: Path
    batch: Batch
    planned: tuple[Planned, ...]
    """The attempts that will run."""
    kept: int | None = None
    """How many attempts of a continued batch keep their result."""


@dataclass(frozen=True, slots=True)
class AttemptStarted:
    planned: Planned


class Phase(StrEnum):
    SETUP = "setup"
    RUNNING = "running"
    STOPPING = "stopping"
    SAVING = "saving"
    GRADING = "grading"
    CLEANUP = "cleanup"


@dataclass(frozen=True, slots=True)
class Spent:
    """What the model proxy's log says about the running attempt."""

    turns: int
    charges: Charges | None


@dataclass(frozen=True, slots=True)
class AttemptEnded:
    result: Result


@dataclass(frozen=True, slots=True)
class BatchEnded:
    results: tuple[Result, ...]
    left: int
    """How many attempts still have no outcome, so that `bench continue` would run them."""


@dataclass(frozen=True, slots=True)
class Remark:
    """Anything else worth a line, such as a warning."""

    text: str
    mark: Mark | None = None


type Event = Working | BatchStarted | AttemptStarted | Phase | Spent | AttemptEnded | BatchEnded | Remark
type Show = Callable[[Event], None]


def unseen(_event: Event):
    """For work that nobody watches."""


@dataclass(frozen=True, slots=True)
class Running:
    planned: Planned
    since: float
    """On the monotonic clock."""
    phase: Phase = Phase.SETUP
    spent: Spent = Spent(0, Charges(0))


@dataclass(frozen=True, slots=True)
class View:
    """What the display knows. Each event returns a new one."""

    working: tuple[Working, float] | None = None
    """With its start."""
    started: tuple[BatchStarted, float] | None = None
    running: Running | None = None
    done: tuple[Result, ...] = ()


def advance(view: View, event: Event, time: float) -> View:
    match event:
        case Working():
            return replace(view, working=(event, time))
        case BatchStarted():
            return replace(view, started=(event, time))
        case AttemptStarted(planned):
            return replace(view, working=None, running=Running(planned, time))
        case Phase():
            return replace(view, running=replace(view.running, phase=event)) if view.running else view
        case Spent():
            return replace(view, running=replace(view.running, spent=event)) if view.running else view
        case AttemptEnded(result):
            return replace(view, running=None, done=(*view.done, result))
        case BatchEnded():
            return View()
        case Remark():
            return view
        case _:
            assert_never(event)


def facts(planned: Planned, started: BatchStarted):
    """The task and which attempt it is, in columns."""
    task = max(len(row.task) for row in started.planned)
    rounds = str(started.batch.repeat)
    return f"{planned.task:{task}}", f"{f'{planned.attempt}/{rounds}':>{2 * len(rounds) + 1}}"


def describe_total(results: Iterable[Result]):
    """What the attempts cost together, as far as it is known."""
    total = spending(results)
    known = f"at most {dollars(total.usd)}" if total.lost_usd else dollars(total.usd)
    return known + (f" and {total.unknown} unknown" if total.unknown else "")


def with_running(view: View):
    """The results so far, the running attempt's spending among them."""
    if view.running is None:
        return view.done
    evidence = Evidence(reason="", seconds=0, charges=view.running.spent.charges)
    return (*view.done, Errored(view.running.planned, evidence, None))


def live_rows(view: View, time: float):
    """The lines that change in place, each with the status word to color."""
    sign = SPINNER[int(time * FRAMES) % len(SPINNER)]
    rows: list[tuple[str, str]] = []
    if view.working:
        step, since = view.working
        rows.append((f"  {sign} {step.verb:9}", f" {step.object}  {span(int(time - since))}"))
    if view.started and (running := view.running):
        started, since = view.started
        columns = (
            *facts(running.planned, started),
            f"{span(int(time - running.since)):>7}",
            f"{cost(running.spent.charges):>7}",
            f"turn {running.spent.turns}" if running.spent.turns else "",
        )
        rows.append((f"  {sign} {running.phase:9}", f" {'  '.join(columns)}"))
        totals = f"{len(view.done)} of {len(started.planned)} · {span(int(time - since))}"
        rows.extend((("", ""), ("", f"  {totals} · {describe_total(with_running(view))}")))
    return rows


@final
class Display:
    """Writes what the events say. Only its thread uses it."""

    def __init__(self, console: Console):
        self.out = console.out
        self.err = console.err
        self.live = console.err.live
        self.view = View()
        self.drawn: tuple[str, ...] = ()
        self.failed = False

    def draw(self, time: float):
        """Replace the lines that are updated in place. The cursor stays at the start of the first, so that
        whatever else reaches the terminal, such as `^C` or the output of `tee`, overwrites only them."""
        columns = self.err.columns or 0
        rows: list[str] = []
        for label, rest in live_rows(self.view, time) if self.live else ():
            # A full line would wrap in some terminals.
            whole = clip(self.err.text(label + rest), columns - 1)
            painted = whole.replace(label, self.err.paint(label, Style.CYAN), 1)
            rows.append(painted if label else self.err.paint(whole, Style.DIM))
        if tuple(rows) == self.drawn:
            return
        self.drawn = tuple(rows)
        up = f"\x1b[{len(rows) - 1}A" if len(rows) > 1 else ""
        self.err.write("\r\x1b[J" + "\n".join(rows) + up + "\r")

    def clear(self):
        if self.drawn:
            self.drawn = ()
            self.err.write("\r\x1b[J")

    def tell(self, event: Event, time: float):
        """Write the lines that stay."""
        match event:
            case Remark(text, mark):
                self.err.remark(text, mark)
            case BatchStarted():
                self.begin(event)
            case AttemptStarted(planned) if self.view.started and not self.live:
                self.err.row(Mark("", "started", Style.CYAN), *facts(planned, self.view.started[0]))
            case AttemptEnded(result) if self.view.started:
                self.report(result, self.view.started[0])
            case BatchEnded() if self.view.started:
                self.end(event, *self.view.started, time)
            case _:
                pass

    def begin(self, event: BatchStarted):
        batch, attempts = event.batch, len(event.planned)
        self.err.line(batch.name or batch.image, "  ", style=Style.BOLD)
        if event.kept is None:
            limits = describe_limits(attempts // batch.repeat, batch.repeat, batch.cents, batch.timeout)
        else:
            ceiling = describe_ceiling(attempts, batch.cents, batch.timeout)
            limits = f"{counted(attempts, 'attempt')} to run, {event.kept} kept, {ceiling}"
        self.err.line(limits, "  ")
        self.err.line(str(event.folder), style=Style.DIM)
        self.err.line()

    def report(self, result: Result, started: BatchStarted):
        evidence = evidence_of(result)
        if evidence is None:
            return
        # The status word says why a solved or cancelled attempt ended.
        told = result.status in (Status.PASS, Status.CANCELLED)
        reason = evidence.detail if told else evidence.summary
        if result.status is not Status.ERROR:
            reason = clip(reason, REASON_CHARACTERS)
        self.out.row(
            MARKS[result.status],
            *facts(result.planned, started),
            f"{span(round(evidence.seconds)):>7}",
            f"{cost(evidence.charges):>7}",
            note=reason,
        )

    def end(self, event: BatchEnded, started: BatchStarted, since: float, time: float):
        done, planned = len(self.view.done), len(started.planned)
        ran = str(done) if done == planned else f"{done} of {planned}"
        self.out.line()
        for line in describe_scores(event.results):
            # The suite and its score.
            self.out.line(line, "  ", parts={line.partition(",")[0]: Style.BOLD})
        took = f"in {span(int(time - since))} for {describe_total(self.view.done)}"
        self.out.line(f"Ran {ran} {'attempt' if planned == 1 else 'attempts'} {took}", "  ")
        self.out.line(f"Results in {started.folder}", "  ", parts={str(started.folder): Style.CYAN})
        self.err.line()
        if event.left:
            self.err.line(f"Run the {counted(event.left, 'attempt')} without an outcome", style=Style.BOLD)
            self.err.command(f"{RUNNER} bench continue {shlex.quote(str(started.folder))}")
        else:
            self.err.line("Look at the runs", style=Style.BOLD)
            self.err.command(f"{RUNNER} bench watch")

    def handle(self, event: Event, time: float):
        try:
            if not isinstance(event, Phase | Spent):
                self.clear()
                self.tell(event, time)
            self.view = advance(self.view, event, time)
        except Exception as error:
            self.give_up(error)

    def refresh(self):
        try:
            self.draw(monotonic())
        except Exception as error:
            self.give_up(error)

    def give_up(self, error: Exception):
        """Go on without lines that change in place. The first problem is logged, which comes back as a
        remark."""
        self.live = False
        if not self.failed:
            self.failed = True
            logger.error("Progress could not be shown", exc_info=error)


class End(Enum):
    END = 0


type Queued = tuple[Event, float] | End


def run_display(display: Display, queue: SimpleQueue[Queued]):
    while True:
        busy = display.live and (display.view.working or display.view.running)
        try:
            item = queue.get(timeout=1 / FRAMES if busy else None)
        except Empty:
            display.refresh()
            continue
        if isinstance(item, End):
            break
        display.handle(*item)
        # When a pipe such as `tee` takes the results to this terminal, their line comes first.
        if queue.empty() and display.out.terminal:
            display.refresh()
    display.live = False
    display.refresh()


@contextmanager
def displayed(console: Console):
    """Show events on the console until the block ends, and Bench's log messages among them. The function it
    yields returns at once."""
    queue: SimpleQueue[Queued] = SimpleQueue()

    def show(event: Event):
        queue.put((event, monotonic()))

    thread = Thread(target=run_display, args=(Display(console), queue), daemon=True)
    thread.start()
    try:
        with relayed_logs(console.err.stream, lambda text, mark: show(Remark(text, mark))):
            yield show
    finally:
        queue.put(End.END)
        thread.join()
