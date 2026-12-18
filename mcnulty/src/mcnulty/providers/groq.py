"""Groq Chat Completions through the official SDK. The API is stateless, so each request resends the whole
conversation. Groq's Responses API is not used: it is stateless too and rejects reasoning summaries."""

import os
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Literal, TypeIs, get_args
from urllib.parse import urlsplit

from catalog import PROVIDERS, Api, ProviderName, count_tokens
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
from mcnulty.interpreter.tool import TOOL
from mcnulty.model import (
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
    decide,
)

Effort = Literal["none", "default", "low", "medium", "high"]


def is_effort(effort: str) -> TypeIs[Effort]:
    return effort in get_args(Effort)


TOOL_PARAM: ChatCompletionToolParam = {
    "type": "function",
    "function": {"name": TOOL.name, "description": TOOL.description, "parameters": TOOL.parameters},
}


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


def outputs(completion: ChatCompletion):
    found: list[Output] = []
    unknown: list[str] = []
    for choice in completion.choices:
        message = choice.message
        if message.reasoning:
            found.append(Reasoning(text=message.reasoning))
        for call in message.tool_calls or []:
            match call:
                case object(
                    type="function",
                    id=str() as call_id,
                    function=object(name=str() as name, arguments=str() as args),
                ):
                    found.append(FunctionCall(call_id=call_id, name=name, arguments=args))
                case _:
                    unknown.append(model.unknown_type(call))
        if message.content:
            found.append(OutputText(text=message.content))
    return tuple(found), tuple(unknown)


def usage_of(completion: ChatCompletion):
    if completion.usage is None:
        return None
    usage = completion.usage
    try:
        counted = count_tokens(Api.CHAT, usage)
    except ValueError:
        return None
    try:
        completion_details = usage.completion_tokens_details
        return Usage(
            counts=counted,
            reasoning_tokens=completion_details.reasoning_tokens if completion_details else None,
            queue_time=usage.queue_time,
            prompt_time=usage.prompt_time,
            completion_time=usage.completion_time,
            total_time=usage.total_time,
        )
    except AttributeError, ValueError:
        # Invalid provider details fail the reply but leave the charge intact.
        return model.Usage(counts=counted)


def outcome(finish: str | None, usage: model.Usage | None, output: tuple[Output, ...]):
    # The SDK does not validate replies, and its type lacks content_filter.
    match finish:
        case "length":
            return Failure.INCOMPLETE
        case "content_filter":
            return Failure.REFUSAL
        case "stop" | "tool_calls" if isinstance(usage, Usage):
            return decide(output)
        case _:
            return Failure.ERROR


def send(client: Groq, request: Request):
    if not is_effort(request.effort):
        message = f"Groq does not accept effort {request.effort!r}"
        raise ValueError(message)
    completion = client.chat.completions.create(
        model=request.model,
        messages=list(messages(request.instructions, request.conversation)),
        tools=[TOOL_PARAM],
        parallel_tool_calls=False,
        reasoning_effort=request.effort,
        max_completion_tokens=request.max_output_tokens,
    )
    usage = usage_of(completion)
    output, unknown = outputs(completion)
    choices = completion.choices
    finish = choices[0].finish_reason if len(choices) == 1 else None
    result = Failure.ERROR if unknown else outcome(finish, usage, output)
    match completion:
        case object(system_fingerprint=(str() | None) as fingerprint, x_groq=object(id=str()) | None):
            request_id = completion.x_groq.id if completion.x_groq else None
        case _:
            fingerprint = request_id = None
            result = Failure.ERROR
    return Reply(
        id=completion.id,
        model=completion.model,
        output=output,
        usage=usage,
        result=result,
        unknown_output=unknown,
        finish_reason=finish,
        system_fingerprint=fingerprint,
        x_groq_id=request_id,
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


GROQ = PROVIDERS[ProviderName.GROQ]
API_PATH = urlsplit(GROQ.base_url).path


@contextmanager
def connect() -> Generator[Respond]:
    # GROQ_BASE_URL is the API base URL, as for OpenAI. The SDK adds API_PATH itself, so it gets the URL
    # without it.
    base_url = os.environ.get(GROQ.url_variable, GROQ.base_url).rstrip("/")
    if not base_url.endswith(API_PATH):
        message = f"{GROQ.url_variable} must end with {API_PATH}"
        raise ValueError(message)
    with Groq(base_url=base_url.removesuffix(API_PATH)) as client:
        yield partial(respond, client)


PROVIDER = Provider(
    # Max output tokens is 65,536. High effort: at medium it planned too little to follow up on what it found.
    models={"openai/gpt-oss-120b": Terms(65_536, ("low", "medium", "high"), "high")},
    connect=connect,
)
