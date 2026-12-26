"""DeepInfra Chat Completions through OpenAI's SDK. The API is stateless, so each request resends the whole
conversation."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from functools import partial

from openai import BadRequestError, OpenAI, OpenAIError, RateLimitError
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionAssistantMessageParam,
    ChatCompletionFunctionToolParam,
    ChatCompletionMessageFunctionToolCallParam,
    ChatCompletionMessageParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionToolMessageParam,
    ChatCompletionUserMessageParam,
)
from openai.types.shared_params import FunctionDefinition
from pydantic import AliasPath, BaseModel, Field, NonNegativeFloat, NonNegativeInt

from mcnulty.model import (
    Conversation,
    FunctionCall,
    FunctionCallOutput,
    Message,
    Output,
    OutputText,
    Reasoning,
    Reply,
    Request,
    RequestFailed,
    Respond,
    StopReason,
    ToolOffer,
    Usage,
    cut_off,
    decide,
)
from mcnulty.providers.deepinfra.provider import count_tokens
from mcnulty.tool import RUN, Tool


def tool_param(tool: Tool) -> ChatCompletionFunctionToolParam:
    function: FunctionDefinition = {
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.parameters,
    }
    return {"type": "function", "function": function}


TOOL_PARAM = tool_param(RUN)

RETRIES = 8
"""So a short outage does not end a long run: refused at once each time, a request fails after 30 to 40
seconds. A provider that never answers takes the SDK's 10 minutes each time, unless `--minutes` ends the
run."""


class UsageDetails(BaseModel, frozen=True, strict=True):
    reasoning_tokens: NonNegativeInt | None = Field(
        default=None, validation_alias=AliasPath("completion_tokens_details", "reasoning_tokens")
    )
    estimated_cost: NonNegativeFloat | None = None
    """DeepInfra's own price for the reply in USD, to compare with ours."""


class ReplyDetails(BaseModel, frozen=True):
    finish_reason: str | None
    unknown_output: tuple[str, ...] = ()
    """Types of tool calls McNulty does not read. Any makes the turn an error."""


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
            case ToolOffer():
                # The API has no such item. The request lists the tool beside `run`.
                pass
            case Reply():
                yield assistant_message(entry)


def outputs(completion: ChatCompletion):
    """The items McNulty reads, and the types of any other tool calls."""
    found: list[Output] = []
    unknown: list[str] = []
    for choice in completion.choices:
        message = choice.message
        # The SDK's message type has no field for reasoning.
        extra = ReasoningMessage.model_validate(message, from_attributes=True)
        if extra.reasoning_content:
            found.append(Reasoning(text=extra.reasoning_content))
        for call in message.tool_calls or []:
            # Some hosts leave out the type, and the SDK then reads a function call.
            if call.type is None or call.type == "function":  # pyright: ignore[reportUnnecessaryComparison]
                # A null reads as an empty text, which the model is asked to correct.
                name, arguments = call.function.name or "", call.function.arguments or ""
                found.append(FunctionCall(call_id=call.id or "", name=name, arguments=arguments))
            else:
                unknown.append(str(call.type))
        if message.content:
            found.append(OutputText(text=message.content))
    return tuple(found), tuple(unknown)


def usage_of(completion: ChatCompletion):
    if completion.usage is None:
        return None
    usage = completion.usage.model_dump()
    try:
        return Usage(tokens=count_tokens(usage), details=UsageDetails.model_validate(usage))
    except ValueError:
        return None


def send(client: OpenAI, request: Request):
    offered = request.offered
    completion = client.chat.completions.create(
        model=request.model,
        messages=list(messages(request.instructions, request.conversation)),
        # DeepInfra documents no way to require a tool, so the conversation asks for it.
        tools=[TOOL_PARAM, tool_param(offered)] if offered else [TOOL_PARAM],
        # DeepInfra's docs do not list this parameter, so a reply can still hold several calls.
        parallel_tool_calls=False,
        reasoning_effort=request.effort.value,
        max_tokens=request.max_output_tokens,
    )
    # The SDK does not validate replies, so fields can be missing and any string can arrive.
    if completion.choices is None:  # pyright: ignore[reportUnnecessaryComparison]
        message = f"the reply holds no choices: {completion.model_extra}"
        raise RequestFailed(message)
    usage = usage_of(completion)
    output, unknown = outputs(completion)
    finish: list[str] = [choice.finish_reason for choice in completion.choices]
    match finish:
        case ["length"]:
            # Without valid usage the reply cannot be charged, so the run ends.
            result = StopReason.INCOMPLETE if usage is None or unknown else cut_off(output)
        case ["content_filter"]:
            result = StopReason.REFUSAL
        case ["stop" | "tool_calls"] if usage is not None and not unknown:
            result = decide(output, offered)
        case _:
            result = StopReason.ERROR
    return Reply(
        id=completion.id,
        model=completion.model,
        output=output,
        usage=usage,
        result=result,
        details=ReplyDetails(finish_reason=finish[0] if len(finish) == 1 else None, unknown_output=unknown),
    )


def respond(client: OpenAI, request: Request):
    try:
        return send(client, request)
    except OpenAIError as error:
        match error:
            # Bench's proxy uses OpenAI's code for a spent budget.
            case RateLimitError(code="insufficient_quota"):
                return StopReason.COST_LIMIT
            case BadRequestError(code="context_length_exceeded"):
                return StopReason.CONTEXT_LIMIT
            case _:
                raise RequestFailed(str(error)) from error
    except (AttributeError, TypeError, ValueError) as error:
        # The SDK does not validate replies, so a broken one fails where it is read.
        message = f"the reply could not be read: {error}"
        raise RequestFailed(message) from error


@contextmanager
def connect(base_url: str, api_key: str) -> Generator[Respond]:
    with OpenAI(api_key=api_key, base_url=base_url, max_retries=RETRIES) as client:
        yield partial(respond, client)
