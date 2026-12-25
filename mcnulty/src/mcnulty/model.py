"""Provider-neutral model types. A `details` field holds the provider's own record, which only that
provider and the trace read."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ValidationError

from mcnulty.providers.base import Effort, Tokens
from mcnulty.tool import RUN, Script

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


type Input = Message | FunctionCallOutput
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
    result: Call | Answer | Malformed | Failure
    details: BaseModel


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


def describe(error: ValidationError):
    """What is wrong with a call's arguments or the options, one part per field."""
    problems = error.errors(include_url=False, include_context=False, include_input=False)
    return "; ".join(
        f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        if problem["loc"]
        else problem["msg"]
        for problem in problems[:SHOWN_PROBLEMS]
    )


UNANSWERED = Malformed("Your reply held neither a tool call nor a final answer.")


def refused(output: tuple[Output, ...]):
    return any(isinstance(item, Refusal) for item in output)


def decide(output: tuple[Output, ...]) -> Call | Answer | Malformed | Failure:
    """Result of a completed reply: one tool call or a final answer."""
    if refused(output):
        return StopReason.REFUSAL
    calls = [item for item in output if isinstance(item, FunctionCall)]
    if not calls:
        text = "".join(item.text for item in output if isinstance(item, OutputText))
        return Answer(text) if text.strip() else UNANSWERED
    call = calls[0]
    if len(calls) != 1:
        return Malformed(f"Your reply held {len(calls)} tool calls, and only one is allowed.")
    if call.name != RUN.name:
        return Malformed(f"There is no tool named {call.name[:NAME_CHARACTERS]!r}.")
    if not call.call_id:
        return Malformed("Your tool call had no ID.")
    try:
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
