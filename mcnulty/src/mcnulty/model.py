"""Provider-neutral model types. Provider modules subclass `Usage` and `Reply` to keep their extra fields."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from catalog import Tokens
from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, ValidationError, model_serializer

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
    """McNulty's own facts about a model. Prices are in `catalog`."""

    max_output_tokens: int
    """Per reply, reasoning included."""
    efforts: tuple[str, ...]
    """Accepted reasoning efforts."""
    default_effort: str
    """One of `efforts`, used when none is given."""


class Usage(BaseModel, frozen=True, strict=True):
    """Built from `catalog.count_tokens`, which checks the counts."""

    counts: Tokens = Field(exclude=True)

    @model_serializer(mode="wrap")
    def trace(self, serialize: SerializerFunctionWrapHandler) -> dict[str, object]:
        """The trace keeps token counts beside provider-specific fields."""
        return dict(
            input_tokens=self.counts.inputs,
            cached_tokens=self.counts.cached,
            cache_write_tokens=self.counts.written,
            output_tokens=self.counts.outputs,
            **serialize(self),
        )

    @property
    def tokens(self):
        return self.counts.inputs + self.counts.outputs


class Reply(BaseModel, frozen=True):
    id: str
    model: str
    """Model name returned by the API."""
    output: tuple[Output, ...]
    usage: Usage | None
    """None if missing or invalid."""
    result: Call | Answer | Failure
    unknown_output: tuple[str, ...] = ()
    """Unsupported or malformed items block both answers and tool calls."""


def unknown_type(item: object):
    match item:
        case object(type=str() as tag):
            return tag
        case _:
            return "invalid output"


type Conversation = tuple[Input | Reply, ...]


def latest(conversation: Conversation) -> tuple[Reply | None, tuple[Input, ...]]:
    """Last reply and the inputs after it."""
    inputs: list[Input] = []
    for entry in reversed(conversation):
        if isinstance(entry, Reply):
            return entry, tuple(reversed(inputs))
        inputs.append(entry)
    return None, tuple(reversed(inputs))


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
    models: Mapping[str, Terms]
    """Keyed by the provider's model name."""
    connect: Callable[[], AbstractContextManager[Respond]]
    """Opens an SDK client configured from the provider's environment variables."""
