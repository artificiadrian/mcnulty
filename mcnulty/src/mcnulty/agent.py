import os
import secrets
import shutil
import signal
import sys
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from time import monotonic
from types import FrameType
from typing import TextIO

from mcnulty import archive, trace
from mcnulty.limits import Limits
from mcnulty.model import (
    Answer,
    Call,
    Conversation,
    FunctionCallOutput,
    Input,
    Malformed,
    Message,
    Reply,
    Request,
    Respond,
    StopReason,
    ToolOffer,
)
from mcnulty.notebook import RECENT, Cell, notebook
from mcnulty.prompts import (
    after_clearing,
    after_shortening,
    budget_used,
    correction,
    instructions,
    notes_correction,
    notes_request,
)
from mcnulty.providers.base import Pricing, cost, in_usd
from mcnulty.providers.selection import Selection
from mcnulty.report import finish_report, keep_plain_report, report_stop
from mcnulty.tool import COMPACT, Compact, Script
from mcnulty.worker import Execution, SessionError

type Worker = Callable[[Script], Execution]
MISTAKES = 3
"""Malformed replies in a row that end the run."""


@dataclass(frozen=True, slots=True)
class Context:
    """What stays the same during a run."""

    respond: Respond
    worker: Worker
    selection: Selection
    limits: Limits
    system: str
    task: Message
    out: Path
    trace: TextIO
    start: float
    """On the monotonic clock."""
    compact_at: int
    """Tokens of context after which the conversation is shortened."""
    fresh_starts: int
    """How many shortenings at most leave the model without its notes in view."""

    @property
    def deadline(self):
        return self.start + self.limits.minutes * 60 if self.limits.minutes else None

    def spent(self, state: State):
        return budget_used(self.limits, state.turn, monotonic() - self.start, state.usd)


@dataclass(frozen=True, slots=True)
class Shortening:
    """An open request for notes. It joins the conversation only while it is open."""

    inputs: tuple[Input, ...]
    fresh_part: int | None
    """The part of the run that a fresh start opens. None when the notes stay in view."""
    tries: int = 1


@dataclass(frozen=True, slots=True)
class State:
    """Where a run stands. Each step returns a new one."""

    conversation: Conversation
    turn: int = 0
    tokens: int = 0
    cost: int = 0
    """Billionths of a USD."""
    mistakes: int = 0
    """Malformed replies in a row."""
    cells: tuple[Cell, ...] = ()
    names: str = ""
    """What the interpreter holds, as it last said."""
    jobs: str = ""
    shortening: Shortening | None = None
    asked: int = 0
    """How many calls there were when notes were last asked for."""
    part: int = 0
    """The part of the run in which the last fresh start happened."""

    @property
    def usd(self):
        return in_usd(self.cost)

    def after(self, reply: Reply, pricing: Pricing):
        """The counts with `reply` in them. The conversation grows only once the reply was acted on."""
        return replace(
            self,
            tokens=self.tokens + (reply.usage.total if reply.usage else 0),
            cost=self.cost + (cost(pricing, reply.usage.tokens) if reply.usage else 0),
            mistakes=self.mistakes + 1 if isinstance(reply.result, Malformed) else 0,
        )


def progress(state: State, what: str):
    line = f"turn {state.turn}: {what}, {state.tokens:,} tokens, ${state.usd:.2f}"
    print(line, file=sys.stderr, flush=True)


def limit_reached(context: Context, state: State):
    if context.limits.usd and state.usd >= context.limits.usd:
        return StopReason.COST_LIMIT
    if context.deadline and monotonic() >= context.deadline:
        return StopReason.TIME_LIMIT
    return None


class TimeUp(BaseException):
    """The run's time ended during a model request. Not an Exception, because the SDKs retry after those."""


def end_request(_signum: int, _frame: FrameType | None):
    raise TimeUp


@contextmanager
def until(deadline: float | None):
    """Raise TimeUp at the deadline. A signal, because the SDKs' own timeout starts again with each retry."""
    if deadline is None:
        yield
        return
    previous = signal.signal(signal.SIGALRM, end_request)
    try:
        # Zero would switch the timer off.
        _ = signal.setitimer(signal.ITIMER_REAL, max(0.001, deadline - monotonic()))
        yield
    finally:
        _ = signal.setitimer(signal.ITIMER_REAL, 0)
        _ = signal.signal(signal.SIGALRM, previous)


def ask(context: Context, state: State) -> Reply | StopReason:
    model = context.selection.model
    conversation = (*state.conversation, *(state.shortening.inputs if state.shortening else ()))
    request = Request(
        model.name, context.selection.effort, model.max_output_tokens, context.system, conversation
    )
    trace.request(context.trace, state.turn, request)
    try:
        with until(context.deadline):
            return context.respond(request)
    except TimeUp:
        return StopReason.TIME_LIMIT


def reject(context: Context, state: State, malformed: Malformed):
    """Tell the model what was wrong. The reply itself stays out: a provider can refuse a call without a
    result or with broken JSON."""
    message = correction(malformed)
    trace.rejected(context.trace, state.turn, message)
    progress(state, "reply rejected")
    added = Message(content=f"{message} {context.spent(state)}")
    return replace(state, conversation=(*state.conversation, added))


def deliver(context: Context, state: State, answer: Answer):
    text = answer.text.encode("utf-8")
    try:
        report = finish_report(context.out, text)
    except OSError as error:
        # The reply still reaches stdout and the trace.
        print(f"could not save the report: {error}", file=sys.stderr)
        report = BytesIO(text)
    try:
        with report:
            shutil.copyfileobj(report, sys.stdout.buffer)
        _ = sys.stdout.buffer.flush()
    except BrokenPipeError:
        # The reader, such as `head`, has seen enough. Python flushes stdout again as it exits, which would
        # fail once more.
        _ = os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    progress(state, "answered")
    return StopReason.COMPLETED


TRIES = 2
"""Requests for notes before the run goes on with its whole conversation."""


def turns_left(context: Context, state: State):
    return context.limits.turns - state.turn


def part_of_run(context: Context, state: State):
    """Fresh starts divide the run's turns into equal parts, counted from zero."""
    return state.turn * (context.fresh_starts + 1) // context.limits.turns


def with_notes_asked(context: Context, state: State, reply: Reply):
    """Ask for notes when the context has grown long, enough calls came since the last time and a turn
    remains to work with them."""
    size = reply.usage.total if reply.usage else 0
    due = size > context.compact_at and len(state.cells) - state.asked >= RECENT
    if not due or turns_left(context, state) < TRIES:
        return state
    part = part_of_run(context, state)
    fresh = part > state.part
    inputs = (ToolOffer(tool=COMPACT), Message(content=notes_request(fresh=fresh)))
    shortening = Shortening(inputs, part if fresh else None)
    return replace(state, shortening=shortening, asked=len(state.cells))


def ask_again(context: Context, state: State, asked: Shortening, malformed: Malformed):
    """Ask once more, or go on with the whole conversation. Neither counts as the model's mistake."""
    message = notes_correction(malformed)
    trace.rejected(context.trace, state.turn, message)
    progress(state, "notes rejected")
    state = replace(state, mistakes=0)
    if asked.tries >= TRIES or turns_left(context, state) < TRIES:
        return replace(state, shortening=None)
    inputs = (*asked.inputs, Message(content=message))
    return replace(state, shortening=replace(asked, inputs=inputs, tries=asked.tries + 1))


def start_over(context: Context, state: State, compact: Compact):
    """A new conversation from the notes and the notebook, or on a fresh start from neither. The old one,
    with its reasoning, is gone."""
    workspace = (context.out / "workspace").resolve()
    searchable = archive.keep(workspace, state.cells, compact.notes)
    notes = archive.notes_file(workspace, state.cells[-1].number)
    # A full disk can lose the file, and then only the conversation has the notes.
    part = state.shortening.fresh_part if state.shortening else None
    if part is not None and notes.is_file():
        text = after_clearing(notes, state.names, state.jobs, context.spent(state), searchable=searchable)
        progress(state, "fresh start")
        conversation = (context.task, Message(content=text))
        return replace(state, conversation=conversation, shortening=None, part=part)
    mark = f"=== {secrets.token_hex(4)}"
    calls = notebook(state.cells, compact.keep, mark)
    text = after_shortening(
        compact.notes, state.names, state.jobs, calls, context.spent(state), searchable=searchable
    )
    progress(state, "context shortened")
    message = Message(content=text)
    return replace(state, conversation=(context.task, message), shortening=None)


def execute(context: Context, state: State, reply: Reply, call: Call) -> State | StopReason:
    request = call.request
    if context.deadline:
        left = max(1, int(context.deadline - monotonic()))
        request = request.model_copy(update={"timeout": min(request.seconds, left)})
    before = monotonic()

    def record(output: str, exit_code: int, truncated: bool = False):
        seconds = monotonic() - before
        trace.result(context.trace, state.turn, call.call_id, seconds, output, exit_code, truncated)
        return seconds

    try:
        result = context.worker(request)
    except KeyboardInterrupt:
        _ = record("interrupted", 1)
        raise
    except SessionError as error:
        # Model code ended the interpreter or ignored its timeout, so this is the model's outcome.
        _ = record(str(error), 1)
        return StopReason.INTERPRETER_LOST
    seconds = record(result.output, result.exit_code, result.truncated)
    progress(state, f"exit {result.exit_code} in {seconds:.1f} s")
    output = FunctionCallOutput(call_id=call.call_id, output=result.message)
    added = (reply, output, Message(content=context.spent(state)))
    cell = Cell(
        result.call, call.request.code, result.output, result.exit_code, reply.reasoning, result.whole
    )
    after = replace(
        state,
        conversation=(*state.conversation, *added),
        cells=(*state.cells, cell),
        names=result.names,
        jobs=result.jobs,
    )
    return with_notes_asked(context, after, reply)


def act(context: Context, state: State, reply: Reply) -> State | StopReason:
    """Do what the reply asks. Returns where the run stands then, or why it ends."""
    match reply.result:
        case Compact() as compact:
            return start_over(context, state, compact)
        case Malformed() as malformed if state.shortening:
            return ask_again(context, state, state.shortening, malformed)
        case Answer() as answer:
            return deliver(context, state, answer)
        case StopReason() as reason:
            pass
        case Malformed() if state.mistakes >= MISTAKES:
            reason = StopReason.MALFORMED
        case _ if state.turn >= context.limits.turns:
            reason = StopReason.TURN_LIMIT
        case Malformed() as malformed:
            return reject(context, state, malformed)
        case Call() as call:
            return execute(context, state, reply, call)
    progress(state, reason)
    return reason


def run(
    respond: Respond,
    selection: Selection,
    task: str,
    out: Path,
    limits: Limits,
    worker: Worker,
    compact_at: int,
    fresh_starts: int = 0,
):
    """Work on the task in `out`, which `report.prepare` made ready."""
    start = monotonic()
    system = instructions(selection.model, limits, (out / "workspace").resolve())
    first = Message(content=task)
    state = State((first,))
    reason = StopReason.ERROR
    with trace.opened(out / "trace.jsonl") as stream:
        context = Context(
            respond, worker, selection, limits, system, first, out, stream, start, compact_at, fresh_starts
        )
        trace.start(stream, selection, system, task, limits.model_dump(), compact_at, fresh_starts)
        try:
            while True:
                if limit := limit_reached(context, state):
                    reason = limit
                    break
                state = replace(state, turn=state.turn + 1)
                reply = ask(context, state)
                if isinstance(reply, StopReason):
                    reason = reply
                    break
                state = state.after(reply, selection.model.pricing)
                trace.response(stream, state.turn, reply, state.tokens, state.usd)
                step = act(context, state, reply)
                if isinstance(step, StopReason):
                    reason = step
                    break
                state = step
        except KeyboardInterrupt:
            reason = StopReason.CANCELLED
        finally:
            if reason is not StopReason.COMPLETED:
                # The model's draft stays, and the stop reason tells it from a finished report.
                with suppress(OSError):
                    _ = keep_plain_report(out)
            trace.finish(stream, state.turn, reason, state.tokens, state.usd, monotonic() - start)
            report_stop(out, reason)
    return reason
