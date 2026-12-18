import sys
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from time import monotonic

from pydantic import BaseModel, PositiveFloat, PositiveInt

from mcnulty import trace
from mcnulty.kernel import OUTPUT_BYTES
from mcnulty.model import (
    Answer,
    Call,
    ContextFull,
    Conversation,
    Endpoint,
    Failure,
    FunctionCallOutput,
    Message,
    QuotaExhausted,
    Request,
)
from mcnulty.providers import Model
from mcnulty.worker import Execution, Script, SessionError

type Worker = Callable[[Script], Execution]


class Limits(BaseModel, frozen=True, strict=True):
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
    return f"""\
Work on the supplied task. Use run_python to explore, calculate and verify.
Calls share one Python interpreter and its working folder for this task. Imports and variables persist.
The interpreter runs on this machine with the harness's rights. Use what the machine has, and install
what you need when the network allows it.
Print only the output you need, and print it compactly, such as minified JSON without indentation,
because everything a call prints returns to you as input on the next turn.
You have {limits.description}. Each call stops after the timeout you give it and returns at most
{OUTPUT_BYTES // 1024} KiB of output.
Keep what you learn across turns in your persistent variables, and build on it instead of repeating
work you have already done.
Each turn, either call run_python or give your final answer, which ends the run.
State any uncertainty and never invent results.
"""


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
    INVALID_ARGUMENTS = "invalid_arguments"
    CANCELLED = "cancelled"
    ERROR = "error"


def next_action(result: Call | Answer | Failure, turn: int, limits: Limits):
    if isinstance(result, Failure):
        return StopReason(result.value)
    if isinstance(result, Call) and turn >= limits.turns:
        return StopReason.TURN_LIMIT
    return result


def progress(turn: int, what: str, tokens: int, usd: float):
    print(f"turn {turn}: {what}, {tokens:,} tokens, ${usd:.2f}", file=sys.stderr, flush=True)


def run(endpoint: Endpoint, model: Model, task: str, out: Path, limits: Limits, worker: Worker):
    out.mkdir(parents=True, exist_ok=True)
    tokens = 0
    usd = 0.0
    turn = 0
    start = monotonic()
    deadline = start + limits.minutes * 60 if limits.minutes else None
    reason = StopReason.ERROR
    system = instructions(limits)
    conversation: Conversation = (Message(content=task),)
    with (out / "trace.jsonl").open("x", encoding="utf-8") as stream:
        trace.start(stream, model, system, task, limits.model_dump())
        try:
            while True:
                if limits.usd and usd >= limits.usd:
                    reason = StopReason.COST_LIMIT
                    break
                if deadline and monotonic() >= deadline:
                    reason = StopReason.TIME_LIMIT
                    break
                turn += 1
                request = Request(
                    endpoint.model, model.effort, model.terms.max_output_tokens, system, conversation
                )
                trace.request(stream, turn, request)
                try:
                    reply = model.provider.respond(endpoint.client, request)
                except QuotaExhausted:
                    reason = StopReason.COST_LIMIT
                    break
                except ContextFull:
                    reason = StopReason.CONTEXT_LIMIT
                    break
                if reply.usage:
                    tokens += reply.usage.tokens
                    usd += reply.usage.usd(model.terms)
                trace.response(stream, turn, reply, tokens, usd)
                action = next_action(reply.result, turn, limits)
                if isinstance(action, StopReason):
                    reason = action
                    progress(turn, action, tokens, usd)
                    break
                if isinstance(action, Answer):
                    # Exclusive creation never replaces an earlier answer or writes through a link.
                    with (out / "answer.txt").open("x", encoding="utf-8") as answer:
                        _ = answer.write(action.text)
                    reason = StopReason.COMPLETED
                    progress(turn, "answered", tokens, usd)
                    break
                script = action.script
                if deadline:
                    left = max(1, int(deadline - monotonic()))
                    script = script.model_copy(update={"timeout": min(script.seconds, left)})
                before = monotonic()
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
                progress(turn, f"exit {result.exit_code} in {seconds:.1f} s", tokens, usd)
                output = FunctionCallOutput(call_id=action.call_id, output=result.message)
                conversation = (*conversation, reply, output)
        except KeyboardInterrupt:
            reason = StopReason.CANCELLED
        finally:
            trace.finish(stream, turn, reason, tokens, usd, monotonic() - start)
    return reason
