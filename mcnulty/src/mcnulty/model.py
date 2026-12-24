"""Provider-neutral model types. A `details` field holds the provider's own record, which only that
provider and the trace read."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from catalog import Pricing, Tokens, cost
from pydantic import BaseModel, ValidationError

from mcnulty.worker import Script

SHOWN_PROBLEMS = 3
NAME_CHARACTERS = 40
"""Shown of a tool name the model made up."""


class ToolName(StrEnum):
    RUN = "run"


@dataclass(frozen=True, slots=True)
class Tool:
    name: ToolName
    description: str
    schema: type[Script]
    """Pydantic model of the arguments."""

    @property
    def parameters(self) -> dict[str, object]:
        """JSON Schema of the arguments."""
        return self.schema.model_json_schema()


RUN_HELP = """\
Run Python code in the task's persistent interpreter. Imports, variables, functions, the current directory \
and the environment persist across calls, and one call can run any amount of code. Top-level await works; \
use it instead of asyncio.run. The reply shows the printed output, the value of a final expression and the \
names you defined. These helpers are builtins:
- sh(cmd, timeout=None) runs a fresh bash in the current directory and environment and returns a Result \
with .stdout, .stderr and .returncode. As the final expression it shows the output. In async code use \
await ash(cmd, timeout=None). Pass commands as raw strings, r"...", so backslashes reach bash.
- bg(cmd) or bg(coroutine) starts a job that keeps running after the call, with output in WORKSPACE/bg/. \
A job has .done, .read() for new output, .result() and .cancel(), and can be awaited. \
wait(*jobs, timeout=None, first=False) blocks until they finish; with no jobs it waits for all. Each \
reply lists running jobs and, once, those that finished. In a coroutine job, run commands with \
await ash(cmd): a call's timeout spares those, but stops processes the job starts in other ways. Run \
long CPU-bound work with sh or bg as its own process, because it stalls the interpreter.
- as_json(), find_links() and find_forms() parse text, bytes, a Result or an HTTP response.
- WORKSPACE is the initial working folder.
Make HTTP requests with httpx or requests. Targets often use self-signed certificates, so pass \
verify=False."""

TOOLS = (Tool(ToolName.RUN, RUN_HELP, Script),)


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
    tool: ToolName
    """Which tool the model called, declared here and recorded in the trace, never inferred from arguments."""
    request: Script


@dataclass(frozen=True, slots=True)
class Answer:
    text: str


class Failure(StrEnum):
    INVALID_ARGUMENTS = "invalid_arguments"
    REFUSAL = "refusal"
    INCOMPLETE = "incomplete"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class Malformed:
    """A reply the model can correct. It stays out of the conversation, so the model learns of it only from
    `problem`."""

    problem: str
    reason: Failure
    """How the run ends when the model keeps making mistakes."""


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
    tokens: Tokens
    details: BaseModel

    @property
    def total(self):
        return self.tokens.inputs + self.tokens.outputs

    def usd(self, pricing: Pricing):
        return cost(pricing, self.tokens) / 1e9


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
    effort: str
    max_output_tokens: int
    instructions: str
    conversation: Conversation


def describe(error: ValidationError):
    """What is wrong with a call's arguments, one part per field."""
    problems = error.errors(include_url=False, include_context=False, include_input=False)
    return "; ".join(
        f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        if problem["loc"]
        else problem["msg"]
        for problem in problems[:SHOWN_PROBLEMS]
    )


def refused(output: tuple[Output, ...]):
    return any(isinstance(item, Refusal) for item in output)


def decide(output: tuple[Output, ...]) -> Call | Answer | Malformed | Failure:
    """Result of a completed reply: one tool call or a final answer."""
    if refused(output):
        return Failure.REFUSAL
    calls = [item for item in output if isinstance(item, FunctionCall)]
    if not calls:
        text = "".join(item.text for item in output if isinstance(item, OutputText))
        return Answer(text) if text.strip() else unanswered(Failure.ERROR)
    call = calls[0]
    if len(calls) != 1:
        return Malformed(f"Your reply held {len(calls)} tool calls, and only one is allowed.", Failure.ERROR)
    if call.name != ToolName.RUN:
        return Malformed(f"There is no tool named {call.name[:NAME_CHARACTERS]!r}.", Failure.ERROR)
    if not call.call_id:
        return Malformed("Your tool call had no ID.", Failure.ERROR)
    try:
        request = Script.model_validate_json(call.arguments)
    except ValidationError as error:
        return Malformed(
            f"The arguments of your tool call were invalid. {describe(error)}.", Failure.INVALID_ARGUMENTS
        )
    return Call(call.call_id, ToolName.RUN, request)


def unanswered(reason: Failure):
    return Malformed("Your reply held neither a tool call nor a final answer.", reason)


def cut_off(output: tuple[Output, ...]) -> Malformed | Failure:
    """Result of a reply that reached the output limit."""
    if refused(output):
        return Failure.REFUSAL
    return Malformed("Your reply was cut off at the output limit. Write a shorter one.", Failure.INCOMPLETE)


class QuotaExhausted(Exception):
    """Credit or budget spent."""


class ContextFull(Exception):
    """Conversation exceeds the model's context window."""


type Respond = Callable[[Request], Reply]
"""Sends a request. Raises QuotaExhausted, ContextFull or the SDK's error."""


@dataclass(frozen=True, slots=True)
class Provider:
    models: Mapping[str, Terms]
    """Keyed by the provider's model name."""
    connect: Callable[[str, str], AbstractContextManager[Respond]]
    """Opens an SDK client for the given API base URL and key."""
