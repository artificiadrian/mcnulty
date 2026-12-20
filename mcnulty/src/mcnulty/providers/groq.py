"""Groq Chat Completions through the official SDK. The API is stateless, so each request resends the whole
conversation. Groq's Responses API is not used: it is stateless too and rejects reasoning summaries."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Literal, TypeIs, get_args

from catalog import Api, count_tokens
from groq import BadRequestError, Groq, RateLimitError
from groq.types.chat import (
    ChatCompletion,
    ChatCompletionAssistantMessageParam,
    ChatCompletionMessageParam,
    ChatCompletionMessageToolCallParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionToolMessageParam,
    ChatCompletionToolParam,
    ChatCompletionUserMessageParam,
)
from pydantic import BaseModel, NonNegativeFloat, NonNegativeInt, ValidationError

from mcnulty import model
from mcnulty.model import (
    TOOLS,
    ContextFull,
    Conversation,
    Failure,
    FunctionCall,
    FunctionCallOutput,
    Message,
    Output,
    OutputText,
    Provider,
    QuotaExhausted,
    Reasoning,
    RejectedCall,
    Request,
    Respond,
    Terms,
    Tool,
    decide,
)

Effort = Literal["none", "default", "low", "medium", "high"]


def is_effort(effort: str) -> TypeIs[Effort]:
    return effort in get_args(Effort)


def tool_param(tool: Tool) -> ChatCompletionToolParam:
    return {
        "type": "function",
        "function": {"name": tool.name, "description": tool.description, "parameters": tool.parameters},
    }


TOOL_PARAMS: tuple[ChatCompletionToolParam, ...] = tuple(tool_param(tool) for tool in TOOLS)


class Usage(model.Usage, frozen=True):
    reasoning_tokens: NonNegativeInt | None
    queue_time: NonNegativeFloat | None
    prompt_time: NonNegativeFloat | None
    completion_time: NonNegativeFloat | None
    total_time: NonNegativeFloat | None


class Reply(model.Reply, frozen=True):
    finish_reason: str | None
    system_fingerprint: str | None
    x_groq_id: str | None


def assistant_message(reply: model.Reply):
    message = ChatCompletionAssistantMessageParam(role="assistant")
    if text := "".join(item.text for item in reply.output if isinstance(item, OutputText)):
        message["content"] = text
    # Without its earlier reasoning the model loses track across tool calls.
    if reasoning := "\n\n".join(item.text for item in reply.output if isinstance(item, Reasoning)):
        message["reasoning"] = reasoning
    if calls := [item for item in reply.output if isinstance(item, FunctionCall)]:
        message["tool_calls"] = [
            ChatCompletionMessageToolCallParam(
                id=call.call_id, type="function", function={"name": call.name, "arguments": call.arguments}
            )
            for call in calls
        ]
    return message


def messages(instructions: str, conversation: Conversation) -> Iterator[ChatCompletionMessageParam]:
    yield ChatCompletionSystemMessageParam(role="system", content=instructions)
    for entry in conversation:
        match entry:
            case Message():
                yield ChatCompletionUserMessageParam(role="user", content=entry.content)
            case FunctionCallOutput():
                yield ChatCompletionToolMessageParam(
                    role="tool", tool_call_id=entry.call_id, content=entry.output
                )
            case model.Reply():
                yield assistant_message(entry)


def outputs(completion: ChatCompletion) -> Iterator[Output]:
    for choice in completion.choices:
        message = choice.message
        if message.reasoning:
            yield Reasoning(text=message.reasoning)
        for call in message.tool_calls or []:
            yield FunctionCall(call_id=call.id, name=call.function.name, arguments=call.function.arguments)
        if message.content:
            yield OutputText(text=message.content)


def usage_of(completion: ChatCompletion):
    if completion.usage is None:
        return None
    usage = completion.usage
    completion_details = usage.completion_tokens_details
    try:
        # Missing or null cache counts mean zero. Groq does not report cache writes.
        counted = count_tokens(Api.CHAT, usage.model_dump())
        return Usage(
            input_tokens=counted.inputs,
            cached_tokens=counted.cached,
            cache_write_tokens=counted.written,
            output_tokens=counted.outputs,
            reasoning_tokens=completion_details.reasoning_tokens if completion_details else None,
            queue_time=usage.queue_time,
            prompt_time=usage.prompt_time,
            completion_time=usage.completion_time,
            total_time=usage.total_time,
        )
    except ValueError:
        return None


def send(client: Groq, request: Request):
    if not is_effort(request.effort):
        message = f"Groq does not accept effort {request.effort!r}"
        raise ValueError(message)
    completion = client.chat.completions.create(
        model=request.model,
        messages=list(messages(request.instructions, request.conversation)),
        tools=list(TOOL_PARAMS),
        parallel_tool_calls=False,
        reasoning_effort=request.effort,
        max_completion_tokens=request.max_output_tokens,
    )
    usage = usage_of(completion)
    output = tuple(outputs(completion))
    # The SDK does not validate replies, and its type lacks content_filter.
    finish: list[str] = [choice.finish_reason for choice in completion.choices]
    match finish:
        case ["length"]:
            result = Failure.INCOMPLETE
        case ["content_filter"]:
            result = Failure.REFUSAL
        case ["stop" | "tool_calls"] if usage is not None:
            result = decide(output)
        case _:
            result = Failure.ERROR
    return Reply(
        id=completion.id,
        model=completion.model,
        output=output,
        usage=usage,
        result=result,
        finish_reason=finish[0] if len(finish) == 1 else None,
        system_fingerprint=completion.system_fingerprint,
        x_groq_id=completion.x_groq.id if completion.x_groq else None,
    )


class Error(BaseModel, frozen=True):
    message: str
    code: str | None = None
    """Groq sends none for a full context."""
    param: str | None = None


class ErrorBody(BaseModel, frozen=True):
    """Groq's SDK keeps the error body unparsed, unlike OpenAI's, which reads `code` and `param` itself."""

    error: Error


def respond(client: Groq, request: Request):
    try:
        return send(client, request)
    except (RateLimitError, BadRequestError) as error:
        try:
            detail = ErrorBody.model_validate(error.body).error
        except ValidationError:
            # A body of another shape keeps the SDK's error.
            raise error from None
        # Bench's proxy uses OpenAI's code for a spent budget.
        if detail.code == "insufficient_quota":
            raise QuotaExhausted from error
        # Groq checks the model's tool-call arguments and answers with this code when they are not JSON.
        if detail.code == "tool_use_failed":
            raise RejectedCall from error
        # Groq sends no error code for a full context.
        if detail.param == "messages" and "reduce the length" in detail.message:
            raise ContextFull from error
        raise


API_PATH = "/openai/v1"


@contextmanager
def connect(base_url: str | None, api_key: str) -> Generator[Respond]:
    # The base URL is the API base URL, as for OpenAI. The SDK adds API_PATH itself, so it gets the URL
    # without it.
    url = (base_url or f"https://api.groq.com{API_PATH}").rstrip("/")
    if not url.endswith(API_PATH):
        message = f"base URL must end with {API_PATH}"
        raise ValueError(message)
    with Groq(api_key=api_key, base_url=url.removesuffix(API_PATH)) as client:
        yield partial(respond, client)


PROVIDER = Provider(
    # Max output tokens is 65,536. High effort: at medium it planned too little to follow up on what it found.
    models={"openai/gpt-oss-120b": Terms(65_536, ("low", "medium", "high"), "high")},
    connect=connect,
)
