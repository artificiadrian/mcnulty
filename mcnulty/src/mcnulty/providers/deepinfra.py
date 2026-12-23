"""DeepInfra Chat Completions through OpenAI's SDK. The API is stateless, so each request resends the whole
conversation."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Literal, TypeIs, get_args

from catalog import Api, count_tokens
from openai import BadRequestError, OpenAI, RateLimitError
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionAssistantMessageParam,
    ChatCompletionFunctionToolParam,
    ChatCompletionMessageFunctionToolCall,
    ChatCompletionMessageFunctionToolCallParam,
    ChatCompletionMessageParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionToolMessageParam,
    ChatCompletionUserMessageParam,
)
from pydantic import BaseModel, JsonValue, NonNegativeFloat, NonNegativeInt, TypeAdapter, ValidationError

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
    Reply,
    Request,
    Respond,
    Terms,
    Tool,
    Usage,
    decide,
)

Effort = Literal["none", "low", "medium", "high", "xhigh"]


def is_effort(effort: str) -> TypeIs[Effort]:
    return effort in get_args(Effort)


def tool_param(tool: Tool) -> ChatCompletionFunctionToolParam:
    return {
        "type": "function",
        "function": {"name": tool.name, "description": tool.description, "parameters": tool.parameters},
    }


TOOL_PARAMS: tuple[ChatCompletionFunctionToolParam, ...] = tuple(tool_param(tool) for tool in TOOLS)


class CompletionDetails(BaseModel, frozen=True, strict=True):
    reasoning_tokens: NonNegativeInt | None = None


class ChatUsage(BaseModel, frozen=True, strict=True):
    completion_tokens_details: CompletionDetails | None = None
    estimated_cost: NonNegativeFloat | None = None


class UsageDetails(BaseModel, frozen=True, strict=True):
    reasoning_tokens: NonNegativeInt | None
    estimated_cost: NonNegativeFloat | None
    """DeepInfra's own price for the reply in USD, to compare with the catalog's."""


class ReplyDetails(BaseModel, frozen=True):
    finish_reason: str | None


class AssistantMessage(ChatCompletionAssistantMessageParam, total=False):
    """OpenAI's message plus the field in which DeepInfra sends and accepts reasoning."""

    reasoning_content: str


class ReasoningMessage(BaseModel, frozen=True):
    reasoning_content: str | None = None


def assistant_message(reply: Reply):
    message = AssistantMessage(role="assistant")
    if text := "".join(item.text for item in reply.output if isinstance(item, OutputText)):
        message["content"] = text
    # Without its earlier reasoning the model loses track across tool calls.
    if reasoning := "\n\n".join(item.text for item in reply.output if isinstance(item, Reasoning)):
        message["reasoning_content"] = reasoning
    if calls := [item for item in reply.output if isinstance(item, FunctionCall)]:
        message["tool_calls"] = [
            ChatCompletionMessageFunctionToolCallParam(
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
            case Reply():
                yield assistant_message(entry)


def outputs(completion: ChatCompletion) -> Iterator[Output]:
    for choice in completion.choices:
        message = choice.message
        # The SDK's message type has no field for reasoning.
        extra = ReasoningMessage.model_validate(message.model_dump())
        if extra.reasoning_content:
            yield Reasoning(text=extra.reasoning_content)
        for call in message.tool_calls or []:
            if not isinstance(call, ChatCompletionMessageFunctionToolCall):
                continue
            yield FunctionCall(call_id=call.id, name=call.function.name, arguments=call.function.arguments)
        if message.content:
            yield OutputText(text=message.content)


def usage_of(completion: ChatCompletion):
    if completion.usage is None:
        return None
    usage = completion.usage.model_dump()
    try:
        details = ChatUsage.model_validate(usage)
        return Usage(
            tokens=count_tokens(Api.CHAT, usage),
            details=UsageDetails(
                reasoning_tokens=details.completion_tokens_details.reasoning_tokens
                if details.completion_tokens_details
                else None,
                estimated_cost=details.estimated_cost,
            ),
        )
    except ValueError:
        return None


JSON = TypeAdapter(JsonValue)


def is_json(text: str):
    try:
        _ = JSON.validate_json(text)
    except ValidationError:
        return False
    return True


def send(client: OpenAI, request: Request):
    if not is_effort(request.effort):
        message = f"DeepInfra does not accept effort {request.effort!r}"
        raise ValueError(message)
    completion = client.chat.completions.create(
        model=request.model,
        messages=list(messages(request.instructions, request.conversation)),
        tools=list(TOOL_PARAMS),
        # DeepInfra's docs do not list this parameter, so a reply can still hold several calls.
        parallel_tool_calls=False,
        reasoning_effort=request.effort,
        max_tokens=request.max_output_tokens,
    )
    usage = usage_of(completion)
    output = tuple(outputs(completion))
    # The SDK does not validate replies, so any string can arrive here.
    finish: list[str] = [choice.finish_reason for choice in completion.choices]
    match finish:
        case ["length"]:
            result = Failure.INCOMPLETE
        case ["content_filter"]:
            result = Failure.REFUSAL
        case ["stop" | "tool_calls"] if usage is not None:
            result = decide(output)
            # DeepInfra passes on arguments that are not JSON. Resending them could fail every later request.
            if result is Failure.INVALID_ARGUMENTS and not all(
                is_json(item.arguments) for item in output if isinstance(item, FunctionCall)
            ):
                raise RejectedCall(usage)
        case _:
            result = Failure.ERROR
    return Reply(
        id=completion.id,
        model=completion.model,
        output=output,
        usage=usage,
        result=result,
        details=ReplyDetails(finish_reason=finish[0] if len(finish) == 1 else None),
    )


def respond(client: OpenAI, request: Request):
    try:
        return send(client, request)
    except RateLimitError as error:
        # Bench's proxy uses OpenAI's code for a spent budget.
        if error.code == "insufficient_quota":
            raise QuotaExhausted from error
        raise
    except BadRequestError as error:
        if error.code == "context_length_exceeded":
            raise ContextFull from error
        raise


@contextmanager
def connect(base_url: str, api_key: str) -> Generator[Respond]:
    with OpenAI(api_key=api_key, base_url=base_url) as client:
        yield partial(respond, client)


# High effort: at medium gpt-oss planned too little to follow up on what it found.
PROVIDER = Provider(
    models={
        "openai/gpt-oss-120b": Terms(65_536, ("low", "medium", "high"), "high"),
        "Qwen/Qwen4-35B-A3B": Terms(65_536, ("none", "low", "high", "xhigh"), "high"),
    },
    connect=connect,
)
