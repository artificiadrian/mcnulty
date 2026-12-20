import sys
from collections.abc import Callable
from contextlib import suppress
from enum import StrEnum
from pathlib import Path
from time import monotonic

from catalog import cost
from pydantic import BaseModel, PositiveFloat, PositiveInt

from mcnulty import trace
from mcnulty.interpreter.kernel import OUTPUT_BYTES
from mcnulty.interpreter.tool import TOOL, Execution, Script
from mcnulty.interpreter.worker import SessionError
from mcnulty.model import (
    Answer,
    Call,
    ContextFull,
    Conversation,
    Failure,
    FunctionCallOutput,
    Message,
    QuotaExhausted,
    RejectedCall,
    Request,
    Respond,
)
from mcnulty.providers import Model

type Worker = Callable[[Script], Execution]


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


def instructions(limits: Limits):
    # One line per topic: the model reads every line break, so none wraps a sentence.
    return f"""\
Work on the supplied task. Use {TOOL.name} to explore, calculate and verify.
Calls share one Python interpreter and its working folder for this task. Imports and variables persist, each reply lists them, and one call can run any amount of code.
The interpreter runs on this machine with the harness's rights. Use what the machine has, and install what you need when the network allows it.
You have {limits.description}. Each call stops after the timeout you give it, and a stopped call also stops the processes it started.
Each call's full output is saved in calls/ in the working folder. The reply returns at most {OUTPUT_BYTES // 1024} KiB of it and names the file when it cuts. Everything a reply returns stays in your input for the rest of the task.
A finding counts only when a test you ran shows it, and an approach is ruled out only when you know why it failed. Base judgments on measurements and comparisons, not impressions, and draw conclusions about an output from all of it, not only the part you saw.
Treat results you have established as the ground for your next step, and build on what you found instead of starting over.
Keep working while you have budget left. Give your final answer when the task is done or nothing is left to try.
Your work is judged by the evidence in your final answer: for each claim, show what you ran and what it returned, and the more and stronger the evidence, the better. Also state what you ruled out and why, and anything uncertain. Never invent results.
Each turn, either call {TOOL.name} or give your final answer, which ends the run.
"""  # noqa: E501


class StopReason(StrEnum):
    """Why a run ended. Only cancellation and errors are outside the model's control."""

    COMPLETED = "completed"
    TURN_LIMIT = "turn_limit"
    TIME_LIMIT = "time_limit"
    COST_LIMIT = "cost_limit"
    CONTEXT_LIMIT = "context_limit"
    INTERPRETER_LOST = "interpreter_lost"
    REFUSAL = Failure.REFUSAL.value
    INCOMPLETE = Failure.INCOMPLETE.value
    INVALID_ARGUMENTS = Failure.INVALID_ARGUMENTS.value
    CANCELLED = "cancelled"
    ERROR = Failure.ERROR.value


def next_action(result: Call | Answer | Failure, turn: int, limits: Limits):
    if isinstance(result, Failure):
        return StopReason(result.value)
    if isinstance(result, Call) and turn >= limits.turns:
        return StopReason.TURN_LIMIT
    return result


REJECTED = "Your tool call did not run, because its arguments were not valid JSON."


def budget_used(limits: Limits, turn: int, seconds: float, usd: float | None):
    """Only the limits McNulty sets. A caller's own limits are unknown here."""
    used = [f"{turn} of {limits.turns} turns"]
    if limits.minutes:
        used.append(f"{seconds / 60:.0f} of {limits.minutes} minutes")
    if limits.usd and usd is not None:
        used.append(f"${usd:.2f} of ${limits.usd:.2f}")
    return "Used " + (", ".join(used[:-1]) + " and " + used[-1] if len(used) > 1 else used[0]) + "."


def progress(turn: int, what: str, tokens: int, usd: float | None):
    total = "tokens and cost unknown" if usd is None else f"{tokens:,} tokens, ${usd:.2f}"
    print(f"turn {turn}: {what}, {total}", file=sys.stderr, flush=True)


def report_stop(out: Path, reason: StopReason):
    # This optional report must never overwrite a file or change the exit status.
    with suppress(OSError), (out / "stop_reason.txt").open("x", encoding="utf-8") as report:
        print(reason, file=report)


def run(respond: Respond, model: Model, task: str, out: Path, limits: Limits, worker: Worker):
    out.mkdir(parents=True, exist_ok=True)
    tokens = 0
    spent = 0
    uncertain = False
    turn = 0
    start = monotonic()
    deadline = start + limits.minutes * 60 if limits.minutes else None
    reason = StopReason.ERROR
    system = instructions(limits)
    conversation: Conversation = (Message(content=task),)

    def usd() -> float | None:
        # Sum integer charges before conversion so rounding cannot buy another turn.
        return None if uncertain else spent / 1e9

    with (out / "trace.jsonl").open("x", encoding="utf-8") as stream:
        trace.start(stream, model, system, task, limits.model_dump())
        try:
            while True:
                if limits.usd and (total := usd()) is not None and total >= limits.usd:
                    reason = StopReason.COST_LIMIT
                    break
                if deadline and monotonic() >= deadline:
                    reason = StopReason.TIME_LIMIT
                    break
                turn += 1
                request = Request(
                    model.name, model.effort, model.terms.max_output_tokens, system, conversation
                )
                trace.request(stream, turn, request)
                try:
                    reply = respond(request)
                    if reply.usage:
                        spent += cost(model.pricing, reply.usage.counts)
                        tokens += reply.usage.tokens
                    else:
                        uncertain = True
                except QuotaExhausted:
                    reason = StopReason.COST_LIMIT
                    break
                except ContextFull:
                    reason = StopReason.CONTEXT_LIMIT
                    break
                except RejectedCall:
                    # No reply exists to add, so the model learns of its call only from this message.
                    trace.rejected(stream, turn, REJECTED)
                    progress(turn, "call rejected", tokens, usd())
                    if turn >= limits.turns:
                        reason = StopReason.TURN_LIMIT
                        break
                    used = budget_used(limits, turn, monotonic() - start, usd())
                    conversation = (*conversation, Message(content=f"{REJECTED} {used}"))
                    continue
                except Exception, KeyboardInterrupt:
                    # An interrupted request may have settled at the provider.
                    uncertain = True
                    raise
                trace.response(stream, turn, reply, tokens, usd())
                action = next_action(reply.result, turn, limits)
                if isinstance(action, StopReason):
                    reason = action
                    progress(turn, action, tokens, usd())
                    break
                if isinstance(action, Answer):
                    # Exclusive creation never replaces an earlier answer or writes through a link.
                    with (out / "answer.txt").open("x", encoding="utf-8") as answer:
                        _ = answer.write(action.text)
                    reason = StopReason.COMPLETED
                    progress(turn, "answered", tokens, usd())
                    break
                script = action.script
                before = monotonic()
                if deadline:
                    left = int(deadline - before)
                    if left < 1:
                        reason = StopReason.TIME_LIMIT
                        break
                    script = script.model_copy(update={"timeout": min(script.seconds, left)})
                try:
                    result = worker(script)
                except KeyboardInterrupt:
                    trace.result(
                        stream, turn, action.call_id, Execution("interrupted", 1), monotonic() - before
                    )
                    raise
                except SessionError as error:
                    failure = Execution(str(error), 1)
                    trace.result(stream, turn, action.call_id, failure, monotonic() - before)
                    # Model code ended the interpreter or ignored its timeout, so this is the model's outcome.
                    reason = StopReason.INTERPRETER_LOST
                    break
                seconds = monotonic() - before
                trace.result(stream, turn, action.call_id, result, seconds)
                progress(turn, f"exit {result.exit_code} in {seconds:.1f} s", tokens, usd())
                output = FunctionCallOutput(call_id=action.call_id, output=result.message)
                used = Message(content=budget_used(limits, turn, monotonic() - start, usd()))
                conversation = (*conversation, reply, output, used)
        except KeyboardInterrupt:
            reason = StopReason.CANCELLED
        finally:
            trace.finish(stream, turn, reason, tokens, spent / 1e9, monotonic() - start, uncertain=uncertain)
            report_stop(out, reason)
    return reason
