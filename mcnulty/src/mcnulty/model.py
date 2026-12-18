"""What the agent loop knows of a model: a conversation of Responses-shaped items, typed replies, usage and
the contract each provider fulfils. Nothing here knows a provider."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from openai import OpenAI
from openai.types.shared import ReasoningEffort
from pydantic import BaseModel, NonNegativeInt, ValidationError, model_validator

from mcnulty.worker import Script


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, object]
    """JSON Schema for the arguments."""


TOOL = Tool(
    "run_python",
    "Run Python code in the task's persistent interpreter and return its combined output.",
    Script.model_json_schema(),
)


class Item(BaseModel, frozen=True, strict=True):
    """One entry of the conversation, named and shaped as in OpenAI's Responses API."""


class Message(Item, frozen=True):
    type: Literal["message"] = "message"
    role: Literal["user"] = "user"
    content: str


class FunctionCallOutput(Item, frozen=True):
    type: Literal["function_call_output"] = "function_call_output"
    call_id: str
    output: str


class Reasoning(Item, frozen=True):
    """The model's reasoning as the provider returns it: a summary or the whole text."""

    type: Literal["reasoning"] = "reasoning"
    text: str


class FunctionCall(Item, frozen=True):
    type: Literal["function_call"] = "function_call"
    call_id: str
    name: str
    arguments: str
    """JSON as the model wrote it."""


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
    """What the provider publishes about a model."""

    max_output_tokens: int
    """The most one reply may use. Reasoning counts toward it, and can use tens of thousands of tokens."""
    prices: tuple[float, float, float, float]
    """Standard US dollars per million tokens: input, cached input, cache write and output."""
    long_context: int | None = None
    """Above this many input tokens a reply costs twice the input rates and 1.5 times the output."""


class Usage(BaseModel, frozen=True, strict=True):
    input_tokens: NonNegativeInt
    cached_tokens: NonNegativeInt
    cache_write_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    """Includes reasoning."""

    @model_validator(mode="after")
    def check_cache(self):
        if self.cached_tokens + self.cache_write_tokens > self.input_tokens:
            raise ValueError("cache_tokens")
        return self

    @property
    def tokens(self):
        return self.input_tokens + self.output_tokens

    def usd(self, terms: Terms):
        """The reply's cost at standard prices."""
        input_rate, cached_rate, write_rate, output_rate = terms.prices
        fresh = self.input_tokens - self.cached_tokens - self.cache_write_tokens
        inputs = fresh * input_rate + self.cached_tokens * cached_rate + self.cache_write_tokens * write_rate
        outputs = self.output_tokens * output_rate
        if terms.long_context is not None and self.input_tokens > terms.long_context:
            return (2 * inputs + 1.5 * outputs) / 1e6
        return (inputs + outputs) / 1e6


def make_usage(inputs: int, cached: int | None, written: int | None, outputs: int):
    """Usage from a provider's counts, or None when they are impossible. A provider without a cache, or
    without cache writes, leaves out their counts."""
    try:
        return Usage(
            input_tokens=inputs,
            cached_tokens=cached or 0,
            cache_write_tokens=written or 0,
            output_tokens=outputs,
        )
    except ValidationError:
        return None


@dataclass(frozen=True, slots=True)
class Reply:
    id: str
    model: str
    """The model that answered, as the provider names it."""
    output: tuple[Output, ...]
    usage: Usage | None
    result: Call | Answer | Failure


type Conversation = tuple[Input | Reply, ...]
"""The task, then each reply and the output of its call, in order."""


def latest(conversation: Conversation) -> tuple[Reply | None, tuple[Input, ...]]:
    """The last reply, if any, and the inputs after it."""
    last, start = None, 0
    for index, entry in enumerate(conversation):
        if isinstance(entry, Reply):
            last, start = entry, index + 1
    return last, tuple(entry for entry in conversation[start:] if not isinstance(entry, Reply))


@dataclass(frozen=True, slots=True)
class Request:
    model: str
    """The model's name where the request goes."""
    effort: ReasoningEffort
    max_output_tokens: int
    instructions: str
    conversation: Conversation


def decide(output: tuple[Output, ...]) -> Call | Answer | Failure:
    """What a finished reply asks for: one call of the tool, or a final answer."""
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
    """The API refused a request because the key's credit or the caller's budget is spent."""


class ContextFull(Exception):
    """The API refused a request because the conversation no longer fits the model's context."""


@dataclass(frozen=True, slots=True)
class Provider:
    base_url: str
    key_variable: str
    """The environment variable that holds the provider's API key."""
    models: Mapping[str, Terms]
    """The models McNulty knows, by the provider's names."""
    respond: Callable[[OpenAI, Request], Reply]
    """Send the request and translate the reply. Raises QuotaExhausted, ContextFull or the SDK's error."""


@dataclass(frozen=True, slots=True)
class Endpoint:
    """Where requests go, and the model's name there. Closing it closes the client."""

    client: OpenAI
    model: str

    def __enter__(self):
        return self

    def __exit__(self, *_: object):
        self.client.close()
