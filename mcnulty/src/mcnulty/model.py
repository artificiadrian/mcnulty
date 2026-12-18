"""Provider-neutral model types. Provider modules subclass `Usage` and `Reply` to keep their extra fields."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, NonNegativeInt, ValidationError, model_validator

from mcnulty.worker import Script


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, object]
    """JSON Schema of the arguments."""


TOOL = Tool(
    "run_python",
    "Run Python code in the task's persistent interpreter and return its combined output.",
    Script.model_json_schema(),
)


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
    """Reasoning summary (OpenAI) or full reasoning text (Groq)."""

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


class Refusal(Item, frozen=True):
    type: Literal["refusal"] = "refusal"
    text: str


type Input = Message | FunctionCallOutput
type Output = Reasoning | FunctionCall | OutputText | Refusal


@dataclass(frozen=True, slots=True)
class Call:
    call_id: str
    script: Script


@dataclass(frozen=True, slots=True)
class Answer:
    text: str


class Failure(StrEnum):
    INVALID_ARGUMENTS = "invalid_arguments"
    REFUSAL = "refusal"
    INCOMPLETE = "incomplete"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class Terms:
    max_output_tokens: int
    """Per reply, reasoning included."""
    prices: tuple[float, float, float, float]
    """USD per million tokens: input, cached input, cache write, output."""
    efforts: tuple[str, ...]
    """Accepted reasoning efforts."""
    default_effort: str
    """One of `efforts`, used when none is given."""
    long_context: int | None = None
    """Input tokens above which input costs 2x and output 1.5x."""


class Usage(BaseModel, frozen=True, strict=True):
    input_tokens: NonNegativeInt
    cached_tokens: NonNegativeInt
    cache_write_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    """Includes reasoning tokens."""

    @model_validator(mode="after")
    def check_cache(self):
        if self.cached_tokens + self.cache_write_tokens > self.input_tokens:
            raise ValueError("cache_tokens")
        return self

    @property
    def tokens(self):
        return self.input_tokens + self.output_tokens

    def usd(self, terms: Terms):
        input_rate, cached_rate, write_rate, output_rate = terms.prices
        fresh = self.input_tokens - self.cached_tokens - self.cache_write_tokens
        inputs = fresh * input_rate + self.cached_tokens * cached_rate + self.cache_write_tokens * write_rate
        outputs = self.output_tokens * output_rate
        if terms.long_context is not None and self.input_tokens > terms.long_context:
            return (2 * inputs + 1.5 * outputs) / 1e6
        return (inputs + outputs) / 1e6


class Reply(BaseModel, frozen=True):
    id: str
    model: str
    """Model name returned by the API."""
    output: tuple[Output, ...]
    usage: Usage | None
    """None if missing or invalid."""
    result: Call | Answer | Failure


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
    effort: str
    max_output_tokens: int
    instructions: str
    conversation: Conversation


def decide(output: tuple[Output, ...]) -> Call | Answer | Failure:
    """Result of a completed reply: one tool call or a final answer."""
    if any(isinstance(item, Refusal) for item in output):
        return Failure.REFUSAL
    calls = [item for item in output if isinstance(item, FunctionCall)]
    if not calls:
        text = "".join(item.text for item in output if isinstance(item, OutputText))
        return Answer(text) if text.strip() else Failure.ERROR
    if len(calls) != 1 or calls[0].name != TOOL.name or not calls[0].call_id:
        return Failure.ERROR
    try:
        script = Script.model_validate_json(calls[0].arguments)
    except ValidationError:
        return Failure.INVALID_ARGUMENTS
    return Call(calls[0].call_id, script)


class QuotaExhausted(Exception):
    """Credit or budget spent."""


class ContextFull(Exception):
    """Conversation exceeds the model's context window."""


class RejectedCall(Exception):
    """The provider rejected the model's tool call instead of returning it, so there is no reply."""


type Respond = Callable[[Request], Reply]
"""Sends a request. Raises QuotaExhausted, ContextFull, RejectedCall or the SDK's error."""


@dataclass(frozen=True, slots=True)
class Provider:
    key_variable: str
    models: Mapping[str, Terms]
    """Keyed by the provider's model name."""
    connect: Callable[[], AbstractContextManager[Respond]]
    """Opens an SDK client configured from the provider's environment variables."""
