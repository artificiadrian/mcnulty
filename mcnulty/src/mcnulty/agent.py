import os
import shutil
import signal
import sys
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from enum import StrEnum
from io import BytesIO
from pathlib import Path
from time import monotonic
from types import FrameType
from typing import TextIO

from pydantic import BaseModel, PositiveFloat, PositiveInt

from mcnulty import trace
from mcnulty.kernel.capture import OUTPUT_BYTES
from mcnulty.machine import catalog
from mcnulty.model import (
    Answer,
    Call,
    ContextFull,
    Conversation,
    Failure,
    FunctionCallOutput,
    Input,
    Malformed,
    Message,
    QuotaExhausted,
    Reply,
    Request,
    Respond,
)
from mcnulty.providers.base import Model, Pricing, cost, in_usd
from mcnulty.providers.selection import Selection
from mcnulty.report import finish_report, keep_plain_report, report_stop
from mcnulty.tool import Script
from mcnulty.worker import Execution, SessionError

type Worker = Callable[[Script], Execution]
type Added = tuple[Input | Reply, ...]
"""What a turn adds to the conversation."""

MISTAKES = 3
"""Malformed replies in a row that end the run."""


def listed(parts: list[str]):
    """The parts as a phrase, such as `a, b and c`."""
    *first, last = parts
    return f"{', '.join(first)} and {last}" if first else last


class Limits(BaseModel, frozen=True, strict=True, extra="forbid"):
    turns: PositiveInt = 200
    minutes: PositiveInt | None = None
    """Checked between turns. It also ends a model request and cuts each call's timeout to the time left."""
    usd: PositiveFloat | None = None
    """Model spending at standard prices, checked between turns."""

    @property
    def description(self):
        budget = [f"{self.turns} turns"]
        if self.minutes:
            budget.append(f"{self.minutes} minutes")
        if self.usd:
            budget.append(f"${self.usd:.2f} of model spending")
        return listed(budget)


def instructions(model: Model, limits: Limits, workspace: Path):
    # One line per topic: the model reads every line break, so none wraps a sentence.
    return f"""\
Work on the supplied task. Your tool, run, executes Python on this machine with the harness's rights.
Its description covers the interpreter and the builtin helpers for shell commands, background jobs and parsing responses.
You are powered by the model {model.name}.
{catalog()} Install what you need when the network allows it.
Your workspace is the folder {workspace}. The interpreter starts there.
You have {limits.description}. A call that reaches its timeout also stops the processes it started, except bg jobs.
Nobody answers questions during the run. When something is unclear, make a reasonable assumption and state it in the report.
Each reply starts with the call's number, such as [call 12], and that call's full output is saved as {workspace}/calls/0012.out. The reply returns at most {OUTPUT_BYTES // 1024} KiB of it, the start and the end, and names the file when it cuts. Everything a reply returns stays in your input for the rest of the task, so keep large results in variables and print only what you need.
A finding counts only when a test you ran shows it, and an approach is ruled out only when you know why it failed. Base judgments on measurements and comparisons, not impressions, and draw conclusions about an output from all of it, not only the part you saw.
Treat results you have established as the ground for your next step, and build on what you found instead of starting over.
Each turn, either call run once or give your final answer, which ends the run. Keep working while you have budget left, and answer when the task is done or nothing is left to try.
Keep your report in {workspace}/report.md. Start it when you have your first finding and update it as you learn more. When the file is complete, reply with a short summary instead of calling run. That reply ends the run. If a short answer is all the task needs, skip the file: without one, your reply is saved as the report.
Use Markdown and lead with the conclusion. Keep simple answers short and follow any exact format the task requests.
Support each important claim with the decisive observation and point to the file or call when available. Explain what you tried and what you ruled out when it affects the conclusion.
State uncertainties. If the result is inconclusive, say what you verified, what remains open and why. Never invent results.
"""  # noqa: E501


class StopReason(StrEnum):
    """Why a run ended. Only cancellation and errors are outside the model's control."""

    COMPLETED = "completed"
    TURN_LIMIT = "turn_limit"
    TIME_LIMIT = "time_limit"
    COST_LIMIT = "cost_limit"
    CONTEXT_LIMIT = "context_limit"
    INTERPRETER_LOST = "interpreter_lost"
    REFUSAL = "refusal"
    INCOMPLETE = "incomplete"
    MALFORMED = "malformed"
    CANCELLED = "cancelled"
    ERROR = "error"


def next_action(result: Call | Answer | Malformed | Failure, turn: int, limits: Limits, mistakes: int):
    """`mistakes` counts the malformed replies in a row, this one included."""
    if isinstance(result, Failure):
        return StopReason(result.value)
    if isinstance(result, Malformed) and mistakes >= MISTAKES:
        return StopReason.MALFORMED
    if not isinstance(result, Answer) and turn >= limits.turns:
        return StopReason.TURN_LIMIT
    return result


def correction(malformed: Malformed):
    return f"{malformed.problem} Nothing ran. Call run once with code and timeout, or give your final answer."


def budget_used(limits: Limits, turn: int, seconds: float, usd: float):
    """Only the limits McNulty sets. A caller's own limits are unknown here."""
    used = [f"{turn} of {limits.turns} turns"]
    if limits.minutes:
        used.append(f"{seconds / 60:.0f} of {limits.minutes} minutes")
    if limits.usd:
        used.append(f"${usd:.2f} of ${limits.usd:.2f}")
    return f"Used {listed(used)}."


@dataclass(frozen=True, slots=True)
class Context:
    """What stays the same during a run."""

    respond: Respond
    worker: Worker
    selection: Selection
    limits: Limits
    system: str
    out: Path
    trace: TextIO
    start: float
    """On the monotonic clock."""

    @property
    def deadline(self):
        return self.start + self.limits.minutes * 60 if self.limits.minutes else None

    def spent(self, state: State):
        return budget_used(self.limits, state.turn, monotonic() - self.start, state.usd)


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
    request = Request(
        model.name, context.selection.effort, model.max_output_tokens, context.system, state.conversation
    )
    trace.request(context.trace, state.turn, request)
    try:
        with until(context.deadline):
            return context.respond(request)
    except TimeUp:
        return StopReason.TIME_LIMIT
    except QuotaExhausted:
        return StopReason.COST_LIMIT
    except ContextFull:
        return StopReason.CONTEXT_LIMIT


def reject(context: Context, state: State, malformed: Malformed):
    """Tell the model what was wrong. The reply itself stays out: a provider can refuse a call without a
    result or with broken JSON."""
    message = correction(malformed)
    trace.rejected(context.trace, state.turn, message)
    progress(state, "reply rejected")
    return (Message(content=f"{message} {context.spent(state)}"),)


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


def execute(context: Context, state: State, reply: Reply, call: Call) -> Added | StopReason:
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
    return (reply, output, Message(content=context.spent(state)))


def act(context: Context, state: State, reply: Reply) -> Added | StopReason:
    """Do what the reply asks. Returns what to add to the conversation, or why the run ends."""
    match next_action(reply.result, state.turn, context.limits, state.mistakes):
        case StopReason() as reason:
            progress(state, reason)
            return reason
        case Malformed() as malformed:
            return reject(context, state, malformed)
        case Answer() as answer:
            return deliver(context, state, answer)
        case Call() as call:
            return execute(context, state, reply, call)


def run(respond: Respond, selection: Selection, task: str, out: Path, limits: Limits, worker: Worker):
    """Work on the task in `out`, which `report.prepare` made ready."""
    start = monotonic()
    system = instructions(selection.model, limits, (out / "workspace").resolve())
    state = State((Message(content=task),))
    reason = StopReason.ERROR
    with trace.opened(out / "trace.jsonl") as stream:
        context = Context(respond, worker, selection, limits, system, out, stream, start)
        trace.start(stream, selection, system, task, limits.model_dump())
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
                added = act(context, state, reply)
                if isinstance(added, StopReason):
                    reason = added
                    break
                state = replace(state, conversation=(*state.conversation, *added))
        except KeyboardInterrupt:
            reason = StopReason.CANCELLED
        finally:
            if reason is not StopReason.COMPLETED:
                # The model's draft stays, and the stop reason tells it from a finished report.
                with suppress(OSError):
                    keep_plain_report(out)
            trace.finish(stream, state.turn, reason, state.tokens, state.usd, monotonic() - start)
            report_stop(out, reason)
    return reason
