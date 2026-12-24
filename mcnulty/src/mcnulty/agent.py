import os
import secrets
import sys
from collections.abc import Callable
from contextlib import contextmanager, suppress
from enum import StrEnum
from pathlib import Path
from time import monotonic

from pydantic import BaseModel, PositiveFloat, PositiveInt

from mcnulty import trace
from mcnulty.kernel import OUTPUT_BYTES
from mcnulty.machine import catalog
from mcnulty.model import (
    Answer,
    Call,
    ContextFull,
    Conversation,
    Failure,
    FunctionCallOutput,
    Malformed,
    Message,
    QuotaExhausted,
    Request,
    Respond,
)
from mcnulty.providers.base import Model
from mcnulty.providers.selection import Selection
from mcnulty.worker import Execution, Script, SessionError

type Worker = Callable[[Script], Execution]

MISTAKES = 3
"""Malformed replies in a row that end the run."""


class Limits(BaseModel, frozen=True, strict=True, extra="forbid"):
    turns: PositiveInt = 200
    minutes: PositiveInt | None = None
    """Checked between turns. Each call's timeout is also cut to the time left."""
    usd: PositiveFloat | None = None
    """Model spending at standard prices, checked between turns."""

    @property
    def description(self):
        budget = [f"{self.turns} turns"]
        if self.minutes:
            budget.append(f"{self.minutes} minutes")
        if self.usd:
            budget.append(f"${self.usd:.2f} of model spending")
        return ", ".join(budget[:-1]) + " and " + budget[-1] if len(budget) > 1 else budget[0]


def instructions(model: Model, limits: Limits):
    # One line per topic: the model reads every line break, so none wraps a sentence.
    return f"""\
Work on the supplied task. Your tool, run, executes Python on this machine with the harness's rights.
Its description covers the interpreter and the builtin helpers for shell commands, background jobs and parsing responses.
You are powered by the model {model.name}.
{catalog()} Install what you need when the network allows it.
You have {limits.description}. A call that reaches its timeout also stops the processes it started, except bg jobs.
Nobody answers questions during the run. When something is unclear, make a reasonable assumption and state it in the report.
Each reply starts with the call's number, such as [call 12], and that call's full output is saved as WORKSPACE/calls/0012.out. The reply returns at most {OUTPUT_BYTES // 1024} KiB of it, the start and the end, and names the file when it cuts. Everything a reply returns stays in your input for the rest of the task, so keep large results in variables and print only what you need.
A finding counts only when a test you ran shows it, and an approach is ruled out only when you know why it failed. Base judgments on measurements and comparisons, not impressions, and draw conclusions about an output from all of it, not only the part you saw.
Treat results you have established as the ground for your next step, and build on what you found instead of starting over.
Each turn, either call run once or give your final answer, which ends the run. Keep working while you have budget left, and answer when the task is done or nothing is left to try.
Your final answer is the report. The controller saves it as report.md in WORKSPACE, so leave that path free.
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
    return "Used " + (", ".join(used[:-1]) + " and " + used[-1] if len(used) > 1 else used[0]) + "."


def progress(turn: int, what: str, tokens: int, usd: float):
    print(f"turn {turn}: {what}, {tokens:,} tokens, ${usd:.2f}", file=sys.stderr, flush=True)


def report_stop(out: Path, reason: StopReason):
    # This optional report must never overwrite a file or change the exit status.
    if out.is_symlink():
        return
    with suppress(OSError), (out / "stop_reason.txt").open("x", encoding="utf-8") as report:
        print(reason, file=report)


@contextmanager
def workspace_directory(out: Path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root = os.open(out, flags)
    try:
        with suppress(FileExistsError):
            os.mkdir("workspace", dir_fd=root)
        directory = os.open("workspace", flags, dir_fd=root)
    finally:
        os.close(root)
    try:
        yield directory
    finally:
        os.close(directory)


def check_report_path(out: Path):
    with workspace_directory(out) as directory:
        try:
            _ = os.stat("report.md", dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise FileExistsError(out / "workspace/report.md")


def move_model_report(out: Path):
    """Move a file or link the model left at the report path to report.md.model, so the path holds only
    the controller's report."""
    with workspace_directory(out) as directory, suppress(FileNotFoundError):
        os.rename("report.md", "report.md.model", src_dir_fd=directory, dst_dir_fd=directory)


def save_report(out: Path, data: bytes):
    # Publish only a complete file. Linking fails if anything already owns the report name.
    with workspace_directory(out) as directory:
        name = f".report-{secrets.token_hex(16)}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(name, flags, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                _ = stream.write(data)
            os.link(name, "report.md", src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        finally:
            os.unlink(name, dir_fd=directory)


def run(respond: Respond, selection: Selection, task: str, out: Path, limits: Limits, worker: Worker):
    out.mkdir(parents=True, exist_ok=True)
    if out.is_symlink():
        raise NotADirectoryError(out)
    tokens = 0
    usd = 0.0
    turn = 0
    mistakes = 0
    start = monotonic()
    deadline = start + limits.minutes * 60 if limits.minutes else None
    reason = StopReason.ERROR
    model = selection.model
    system = instructions(model, limits)
    conversation: Conversation = (Message(content=task),)
    path = out / "trace.jsonl"
    began = False
    with path.open("x+", encoding="utf-8") as stream:
        trace.start(stream, selection, system, task, limits.model_dump())
        try:
            check_report_path(out)
            # From here on, a file at the report path is the model's.
            began = True
            while True:
                if limits.usd and usd >= limits.usd:
                    reason = StopReason.COST_LIMIT
                    break
                if deadline and monotonic() >= deadline:
                    reason = StopReason.TIME_LIMIT
                    break
                turn += 1
                request = Request(model.name, selection.effort, model.max_output_tokens, system, conversation)
                trace.request(stream, turn, request)
                try:
                    reply = respond(request)
                except QuotaExhausted:
                    reason = StopReason.COST_LIMIT
                    break
                except ContextFull:
                    reason = StopReason.CONTEXT_LIMIT
                    break
                if reply.usage:
                    tokens += reply.usage.total
                    usd += reply.usage.usd(model.pricing)
                trace.response(stream, turn, reply, tokens, usd)
                mistakes = mistakes + 1 if isinstance(reply.result, Malformed) else 0
                action = next_action(reply.result, turn, limits, mistakes)
                if isinstance(action, StopReason):
                    reason = action
                    progress(turn, action, tokens, usd)
                    break
                if isinstance(action, Malformed):
                    message = correction(action)
                    trace.rejected(stream, turn, message)
                    progress(turn, "reply rejected", tokens, usd)
                    used = budget_used(limits, turn, monotonic() - start, usd)
                    # The reply stays out: a provider can refuse a call without a result or with broken JSON.
                    conversation = (*conversation, Message(content=f"{message} {used}"))
                    continue
                if isinstance(action, Answer):
                    report = action.text.encode("utf-8")
                    try:
                        move_model_report(out)
                        save_report(out, report)
                    except OSError as error:
                        # The report still reaches stdout and the trace.
                        print(f"could not save the report: {error}", file=sys.stderr)
                    _ = sys.stdout.buffer.write(report)
                    _ = sys.stdout.buffer.flush()
                    reason = StopReason.COMPLETED
                    progress(turn, "answered", tokens, usd)
                    break
                request = action.request
                if deadline:
                    left = max(1, int(deadline - monotonic()))
                    request = request.model_copy(update={"timeout": min(request.seconds, left)})
                before = monotonic()
                try:
                    result = worker(request)
                except KeyboardInterrupt:
                    seconds = monotonic() - before
                    trace.result(stream, turn, action.call_id, action.tool, seconds, "interrupted", 1)
                    raise
                except SessionError as error:
                    seconds = monotonic() - before
                    trace.result(stream, turn, action.call_id, action.tool, seconds, str(error), 1)
                    # Model code ended the interpreter or ignored its timeout, so this is the model's outcome.
                    reason = StopReason.INTERPRETER_LOST
                    break
                seconds = monotonic() - before
                trace.result(
                    stream,
                    turn,
                    action.call_id,
                    action.tool,
                    seconds,
                    result.output,
                    result.exit_code,
                    result.truncated,
                )
                progress(turn, f"exit {result.exit_code} in {seconds:.1f} s", tokens, usd)
                output = FunctionCallOutput(call_id=action.call_id, output=result.message)
                used = Message(content=budget_used(limits, turn, monotonic() - start, usd))
                conversation = (*conversation, reply, output, used)
        except KeyboardInterrupt:
            reason = StopReason.CANCELLED
        finally:
            if began and reason is not StopReason.COMPLETED:
                with suppress(OSError):
                    move_model_report(out)
            trace.finish(stream, turn, reason, tokens, usd, monotonic() - start)
            trace.restore(stream, path)
            report_stop(out, reason)
    return reason
