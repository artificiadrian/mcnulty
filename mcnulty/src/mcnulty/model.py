"""Provider-neutral model types. A `details` field holds the provider's own record, which only that
provider and the trace read."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ValidationError

from mcnulty.providers.base import Effort, Tokens
from mcnulty.tool import COMPACT, RUN, Compact, Script, Tool

SHOWN_PROBLEMS = 3
NAME_CHARACTERS = 40
"""Shown of a tool name the model made up."""


class Item(BaseModel, frozen=True, strict=True):
    """Conversation item. Types and fields follow OpenAI's Responses API."""


class Message(Item, frozen=True):
    type: Literal["message"] = "message"
    role: Literal["user"] = "user"
    content: str


class FunctionCallOutput(Item, frozen=True):
    type: Literal["function_call_output"] = "function_call_output"
    call_id: str
    output: str


class ToolOffer(Item, frozen=True):
    """Adds a tool from here on, and the next reply must call it."""

    type: Literal["tool_offer"] = "tool_offer"
    tool: Tool


class Reasoning(Item, frozen=True):
    """Reasoning summary (OpenAI) or full reasoning text (DeepInfra)."""

    type: Literal["reasoning"] = "reasoning"
    text: str


class FunctionCall(Item, frozen=True):
    type: Literal["function_call"] = "function_call"
    call_id: str
    name: str
    arguments: str
    """Raw JSON from the model."""


class OutputText(Item, frozen=True):
    type: Literal["output_text"] = "output_text"
    text: str
    details: BaseModel | None = None
    """None for a provider that adds nothing to the text."""


class Refusal(Item, frozen=True):
    type: Literal["refusal"] = "refusal"
    text: str


type Input = Message | FunctionCallOutput | ToolOffer
type Output = Reasoning | FunctionCall | OutputText | Refusal


@dataclass(frozen=True, slots=True)
class Call:
    call_id: str
    request: Script


@dataclass(frozen=True, slots=True)
class Answer:
    text: str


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

    @property
    def words(self):
        return self.replace("_", " ")


type Failure = Literal[StopReason.REFUSAL, StopReason.INCOMPLETE, StopReason.ERROR]
"""A reply that ends the run at once."""


@dataclass(frozen=True, slots=True)
class Malformed:
    """A reply the model can correct. It stays out of the conversation, so the model learns of it only from
    `problem`."""

    problem: str


class Usage(BaseModel, frozen=True, strict=True):
    tokens: Tokens
    details: BaseModel

    @property
    def total(self):
        return self.tokens.inputs + self.tokens.outputs


class Reply(BaseModel, frozen=True):
    id: str
    model: str
    """Model name returned by the API."""
    output: tuple[Output, ...]
    usage: Usage | None
    """None if missing or invalid."""
    result: Call | Compact | Answer | Malformed | Failure
    details: BaseModel

    @property
    def reasoning(self):
        """What the model thought and wrote besides a call."""
        return "\n\n".join(item.text for item in self.output if isinstance(item, Reasoning | OutputText))


type Conversation = tuple[Input | Reply, ...]


def latest(conversation: Conversation) -> tuple[Reply | None, tuple[Input, ...]]:
    """Last reply and the inputs after it."""
    last, start = None, 0
    for index, entry in enumerate(conversation):
        if isinstance(entry, Reply):
            last, start = entry, index + 1
    return last, tuple(entry for entry in conversation[start:] if not isinstance(entry, Reply))


@dataclass(frozen=True, slots=True)
class Request:
    model: str
    """Provider's model name."""
    effort: Effort
    max_output_tokens: int
    instructions: str
    conversation: Conversation

    @property
    def offered(self):
        """The tool the reply must call, or None when it may call `run` or answer."""
        offers = (entry.tool for entry in reversed(self.conversation) if isinstance(entry, ToolOffer))
        return next(offers, None)


def describe(error: ValidationError):
    """What is wrong with a call's arguments or the options, one part per field."""
    problems = error.errors(include_url=False, include_context=False, include_input=False)
    more = f"; and {len(problems) - SHOWN_PROBLEMS} more" if len(problems) > SHOWN_PROBLEMS else ""
    shown = "; ".join(
        f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        if problem["loc"]
        else problem["msg"]
        for problem in problems[:SHOWN_PROBLEMS]
    )
    return shown + more


UNANSWERED = Malformed("Your reply held neither a tool call nor a final answer.")


def refused(output: tuple[Output, ...]):
    return any(isinstance(item, Refusal) for item in output)


def decide(
    output: tuple[Output, ...], offered: Tool | None = None
) -> Call | Compact | Answer | Malformed | Failure:
    """Result of a completed reply: one call of the offered tool, or else a `run` call or a final answer."""
    if refused(output):
        return StopReason.REFUSAL
    calls = [item for item in output if isinstance(item, FunctionCall)]
    if not calls and offered:
        return Malformed(f"Your reply did not call {offered.name}.")
    if not calls:
        text = "".join(item.text for item in output if isinstance(item, OutputText))
        return Answer(text) if text.strip() else UNANSWERED
    call = calls[0]
    if len(calls) != 1:
        return Malformed(f"Your reply held {len(calls)} tool calls, and only one is allowed.")
    wanted = offered or RUN
    if offered and call.name != offered.name:
        return Malformed(f"Your reply called {call.name[:NAME_CHARACTERS]!r} instead of {offered.name}.")
    if call.name != wanted.name:
        return Malformed(f"There is no tool named {call.name[:NAME_CHARACTERS]!r}.")
    if not call.call_id:
        return Malformed("Your tool call had no ID.")
    try:
        if wanted is COMPACT:
            return Compact.model_validate_json(call.arguments)
        request = Script.model_validate_json(call.arguments)
    except ValidationError as error:
        return Malformed(f"The arguments of your tool call were invalid. {describe(error)}.")
    return Call(call.call_id, request)


def cut_off(output: tuple[Output, ...]) -> Malformed | Failure:
    """Result of a reply that reached the output limit."""
    if refused(output):
        return StopReason.REFUSAL
    return Malformed("Your reply was cut off at the output limit. Write a shorter one.")


class RequestFailed(Exception):
    """A request that failed for any other reason. The client already retried."""


type Respond = Callable[[Request], Reply | Literal[StopReason.COST_LIMIT, StopReason.CONTEXT_LIMIT]]
"""Sends a request. A spent budget or a full context ends the run. Raises RequestFailed."""
