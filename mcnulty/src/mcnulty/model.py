"""Provider-neutral model types. Provider modules subclass `Usage` and `Reply` to keep their extra fields."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from catalog import Pricing, Tokens, cost
from pydantic import BaseModel, NonNegativeInt, ValidationError

from mcnulty.worker import Command, Script


class ToolName(StrEnum):
    RUN_PYTHON = "run_python"
    RUN_SHELL = "run_shell"


@dataclass(frozen=True, slots=True)
class Tool:
    name: ToolName
    description: str
    schema: type[Script | Command]
    """Pydantic model of the arguments."""

    @property
    def parameters(self) -> dict[str, object]:
        """JSON Schema of the arguments."""
        return self.schema.model_json_schema()


RUN_PYTHON_HELP = (
    "Run Python code in the task's persistent interpreter and return its combined output. "
    + "Imports and variables persist across calls. Use Python to parse, filter and keep results."
)
RUN_SHELL_HELP = (
    "Run a shell command with bash in the task's working folder and return its combined output. "
    + "Each call starts fresh: the working directory, exported variables and other shell state do not "
    + "carry over, so keep state in files or in the Python interpreter. Use the shell to run programs."
)

TOOLS = (
    Tool(ToolName.RUN_PYTHON, RUN_PYTHON_HELP, Script),
    Tool(ToolName.RUN_SHELL, RUN_SHELL_HELP, Command),
)
BY_NAME = {tool.name: tool for tool in TOOLS}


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
    tool: ToolName
    """Which tool the model called, declared here and recorded in the trace, never inferred from arguments."""
    request: Script | Command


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

    input_tokens: NonNegativeInt
    cached_tokens: NonNegativeInt
    cache_write_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    """Includes reasoning tokens."""

    @property
    def tokens(self):
        return self.input_tokens + self.output_tokens

    @property
    def counts(self):
        return Tokens(
            inputs=self.input_tokens,
            cached=self.cached_tokens,
            written=self.cache_write_tokens,
            outputs=self.output_tokens,
        )

    def usd(self, pricing: Pricing):
        return cost(pricing, self.counts) / 1e9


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
    call = calls[0]
    if len(calls) != 1 or not call.call_id or call.name not in ToolName:
        return Failure.ERROR
    tool = BY_NAME[ToolName(call.name)]
    try:
        request = tool.schema.model_validate_json(call.arguments)
    except ValidationError:
        return Failure.INVALID_ARGUMENTS
    return Call(call.call_id, tool.name, request)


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
    connect: Callable[[str | None, str], AbstractContextManager[Respond]]
    """Opens an SDK client for the given base URL (None for the provider's default) and key."""
