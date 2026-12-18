from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from openai import BadRequestError, OpenAI, RateLimitError
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionAssistantMessageParam,
    ChatCompletionFunctionToolParam,
    ChatCompletionMessage,
    ChatCompletionMessageFunctionToolCallParam,
    ChatCompletionMessageParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionToolMessageParam,
    ChatCompletionUserMessageParam,
)
from openai.types.responses.function_tool_param import FunctionToolParam
from openai.types.responses.response import Response
from openai.types.responses.response_function_tool_call import ResponseFunctionToolCall
from openai.types.responses.response_input_param import FunctionCallOutput
from openai.types.shared import ReasoningEffort
from pydantic import BaseModel, Field, NonNegativeInt, ValidationError, model_validator

from mcnulty.worker import Script


class Api(StrEnum):
    RESPONSES = "responses"
    """OpenAI's Responses API, which keeps the conversation and summarizes reasoning."""
    CHAT = "chat"
    """Chat Completions, which keeps nothing, so each request sends the whole conversation."""


class ProviderName(StrEnum):
    OPENAI = "openai"
    GROQ = "groq"


@dataclass(frozen=True, slots=True)
class Provider:
    api: Api
    base_url: str
    key_variable: str
    """The environment variable that holds the provider's API key."""


PROVIDERS = {
    ProviderName.OPENAI: Provider(Api.RESPONSES, "https://api.openai.com/v1", "OPENAI_API_KEY"),
    # Groq's Responses API keeps no conversation and rejects reasoning summaries, while its main API,
    # Chat Completions, returns the model's whole reasoning.
    ProviderName.GROQ: Provider(Api.CHAT, "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
}


class ModelName(StrEnum):
    GPT_6_LUNA = "gpt-6-luna"
    GPT_OSS_120B = "openai/gpt-oss-120b"


@dataclass(frozen=True, slots=True)
class Terms:
    """What the provider publishes about a model."""

    provider: ProviderName
    max_output_tokens: int
    """The most one response may use. Reasoning counts toward it, and can use tens of thousands of tokens."""
    prices: tuple[float, float, float, float]
    """Standard US dollars per million tokens: input, cached input, cache write and output."""
    long_context: int | None
    """Above this many input tokens a response costs twice the input rates and 1.5 times the output."""


MODELS = {
    ModelName.GPT_6_LUNA: Terms(ProviderName.OPENAI, 128_000, (0.10, 0.01, 0.125, 0.50), 272_000),
    # Groq reports no cache writes, so the write rate is the input rate.
    ModelName.GPT_OSS_120B: Terms(ProviderName.GROQ, 65_536, (0.15, 0.075, 0.15, 0.60), None),
}


class Model(BaseModel, frozen=True, strict=True):
    # Not strict, so the name may come as text.
    name: Annotated[ModelName, Field(strict=False)] = ModelName.GPT_6_LUNA
    effort: ReasoningEffort = "medium"

    @property
    def terms(self):
        return MODELS[self.name]

    @property
    def provider(self):
        return PROVIDERS[self.terms.provider]


TOOL: FunctionToolParam = {
    "type": "function",
    "name": "run_python",
    "description": "Run Python code in the task's persistent interpreter and return its combined output.",
    "parameters": Script.model_json_schema(),
    "strict": True,
}
CHAT_TOOL: ChatCompletionFunctionToolParam = {
    "type": "function",
    "function": {
        "name": TOOL["name"],
        "description": TOOL["description"] or "",
        "parameters": TOOL["parameters"] or {},
        "strict": True,
    },
}


class AssistantMessage(ChatCompletionAssistantMessageParam, total=False):
    reasoning: str
    """Groq's extra field. Sent back, it keeps the model's train of thought across its tool calls."""


@dataclass(frozen=True, slots=True)
class Call:
    response_id: str
    call_id: str
    script: Script


@dataclass(frozen=True, slots=True)
class ToolOutput:
    call_id: str
    output: str


@dataclass(frozen=True, slots=True)
class Request:
    inputs: str | ToolOutput
    """The task, or the output of the model's last call."""
    previous: str | None = None
    """The response before, which the Responses API keeps with the conversation."""
    history: tuple[ChatCompletionMessageParam, ...] = ()
    """The messages before `inputs`, which Chat Completions needs each time."""


@dataclass(frozen=True, slots=True)
class Answer:
    text: str


class Usage(BaseModel, frozen=True, strict=True):
    input_tokens: NonNegativeInt
    cached_tokens: NonNegativeInt
    cache_write_tokens: NonNegativeInt
    output_tokens: NonNegativeInt

    @model_validator(mode="after")
    def check_cache(self):
        if self.cached_tokens + self.cache_write_tokens > self.input_tokens:
            raise ValueError("cache_tokens")
        return self

    @property
    def tokens(self):
        """Input and output tokens. Output includes reasoning."""
        return self.input_tokens + self.output_tokens

    def usd(self, terms: Terms):
        """The response's cost at standard prices."""
        input_rate, cached_rate, write_rate, output_rate = terms.prices
        fresh = self.input_tokens - self.cached_tokens - self.cache_write_tokens
        inputs = fresh * input_rate + self.cached_tokens * cached_rate + self.cache_write_tokens * write_rate
        outputs = self.output_tokens * output_rate
        if terms.long_context is not None and self.input_tokens > terms.long_context:
            return (2 * inputs + 1.5 * outputs) / 1e6
        return (inputs + outputs) / 1e6


class QuotaExhausted(Exception):
    """The API refused a request because the key's credit or the caller's budget is spent."""


class ContextFull(Exception):
    """The API refused a request because the conversation no longer fits the model's context."""


class Failure(StrEnum):
    INVALID_ARGUMENTS = "invalid_arguments"
    REFUSAL = "refusal"
    INCOMPLETE = "incomplete"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class Reply:
    id: str
    model: str
    status: str | None
    """The response's status, or why the chat completion finished."""
    output: tuple[dict[str, object], ...]
    """The output items, or the chat message, as the API sent them."""
    usage: Usage | None
    raw_usage: dict[str, object] | None
    result: Call | Answer | Failure
    message: AssistantMessage | None = None
    """The chat message as the next request sends it back."""


def make_usage(inputs: int, cached: int | None, written: int | None, outputs: int):
    # A provider without a cache, or without cache writes, leaves out their counts.
    try:
        return Usage(
            input_tokens=inputs,
            cached_tokens=cached or 0,
            cache_write_tokens=written or 0,
            output_tokens=outputs,
        )
    except ValidationError:
        return None


def parse_script(arguments: str):
    try:
        return Script.model_validate_json(arguments)
    except ValidationError:
        return Failure.INVALID_ARGUMENTS


def parse_response(response: Response) -> Call | Answer | Failure:
    if response.status == "incomplete":
        return Failure.INCOMPLETE
    if response.status != "completed":
        return Failure.ERROR
    calls: list[ResponseFunctionToolCall] = []
    for item in response.output:
        if item.type == "message" and any(part.type == "refusal" for part in item.content):
            return Failure.REFUSAL
        if item.type == "function_call":
            calls.append(item)
    if not calls:
        return Answer(response.output_text) if response.output_text.strip() else Failure.ERROR
    if len(calls) != 1 or calls[0].name != TOOL["name"] or not calls[0].call_id or not response.id:
        return Failure.ERROR
    script = parse_script(calls[0].arguments)
    return script if isinstance(script, Failure) else Call(response.id, calls[0].call_id, script)


def parse_completion(completion: ChatCompletion) -> Call | Answer | Failure:
    if len(completion.choices) != 1:
        return Failure.ERROR
    choice = completion.choices[0]
    if choice.finish_reason == "length":
        return Failure.INCOMPLETE
    if choice.finish_reason == "content_filter" or choice.message.refusal:
        return Failure.REFUSAL
    calls = choice.message.tool_calls or []
    if not calls:
        text = choice.message.content or ""
        return Answer(text) if text.strip() else Failure.ERROR
    call = calls[0]
    if len(calls) != 1 or call.type != "function" or call.function.name != TOOL["name"] or not call.id:
        return Failure.ERROR
    script = parse_script(call.function.arguments)
    return script if isinstance(script, Failure) else Call(completion.id, call.id, script)


def chat_input(inputs: str | ToolOutput) -> ChatCompletionMessageParam:
    if isinstance(inputs, str):
        return ChatCompletionUserMessageParam(role="user", content=inputs)
    return ChatCompletionToolMessageParam(role="tool", tool_call_id=inputs.call_id, content=inputs.output)


def resend(message: ChatCompletionMessage):
    """The chat reply as the next request's input."""
    sent = AssistantMessage(role="assistant")
    if message.content is not None:
        sent["content"] = message.content
    calls = [call for call in message.tool_calls or [] if call.type == "function"]
    if calls:
        sent["tool_calls"] = [
            ChatCompletionMessageFunctionToolCallParam(
                id=call.id,
                type="function",
                function={"name": call.function.name, "arguments": call.function.arguments},
            )
            for call in calls
        ]
    reasoning: object = getattr(message, "reasoning", None)
    if isinstance(reasoning, str):
        sent["reasoning"] = reasoning
    return sent


def follow_up(model: Model, call: Call, output: str, sent: Request, reply: Reply):
    result = ToolOutput(call.call_id, output)
    if model.provider.api is Api.RESPONSES:
        return Request(result, call.response_id)
    said = (reply.message,) if reply.message else ()
    return Request(result, history=(*sent.history, chat_input(sent.inputs), *said))


def respond_responses(client: OpenAI, model: Model, instructions: str, request: Request):
    inputs = request.inputs
    response = client.responses.create(
        model=model.name,
        instructions=instructions,
        tools=[TOOL],
        input=inputs
        if isinstance(inputs, str)
        else [FunctionCallOutput(type="function_call_output", call_id=inputs.call_id, output=inputs.output)],
        previous_response_id=request.previous,
        parallel_tool_calls=False,
        reasoning={"effort": model.effort, "summary": "auto"},
        max_output_tokens=model.terms.max_output_tokens,
        service_tier="default",
    )
    usage = None
    if response.usage:
        details = response.usage.input_tokens_details
        written: int | None = getattr(details, "cache_write_tokens", None)
        usage = make_usage(
            response.usage.input_tokens, details.cached_tokens, written, response.usage.output_tokens
        )
    return Reply(
        id=response.id,
        model=response.model,
        status=response.status,
        output=tuple(item.model_dump(mode="json", exclude_none=True) for item in response.output),
        raw_usage=response.usage.model_dump(mode="json") if response.usage else None,
        usage=usage,
        result=parse_response(response) if usage else Failure.ERROR,
    )


def respond_chat(client: OpenAI, model: Model, instructions: str, request: Request):
    system = ChatCompletionSystemMessageParam(role="system", content=instructions)
    completion = client.chat.completions.create(
        model=model.name,
        messages=[system, *request.history, chat_input(request.inputs)],
        tools=[CHAT_TOOL],
        parallel_tool_calls=False,
        reasoning_effort=model.effort,
        max_completion_tokens=model.terms.max_output_tokens,
    )
    usage = None
    if completion.usage:
        details = completion.usage.prompt_tokens_details
        cached = details.cached_tokens if details else None
        usage = make_usage(completion.usage.prompt_tokens, cached, None, completion.usage.completion_tokens)
    messages = [choice.message for choice in completion.choices]
    return Reply(
        id=completion.id,
        model=completion.model,
        status=completion.choices[0].finish_reason if completion.choices else None,
        output=tuple(message.model_dump(mode="json", exclude_none=True) for message in messages),
        raw_usage=completion.usage.model_dump(mode="json", exclude_none=True) if completion.usage else None,
        usage=usage,
        result=parse_completion(completion) if usage else Failure.ERROR,
        message=resend(messages[0]) if len(messages) == 1 else None,
    )


def context_full(error: BadRequestError):
    if error.code == "context_length_exceeded":
        return True
    # Groq names no code, only the field and this message.
    return error.param == "messages" and "reduce the length" in error.message


def respond(client: OpenAI, model: Model, instructions: str, request: Request):
    try:
        if model.provider.api is Api.CHAT:
            return respond_chat(client, model, instructions, request)
        return respond_responses(client, model, instructions, request)
    except RateLimitError as error:
        if error.code == "insufficient_quota":
            raise QuotaExhausted from error
        raise
    except BadRequestError as error:
        if context_full(error):
            raise ContextFull from error
        raise
