"""OpenAI Responses API. The server stores the conversation, so each request sends only new inputs plus
`previous_response_id`."""

from collections.abc import Generator
from contextlib import contextmanager
from functools import partial
from typing import Literal

from openai import BadRequestError, OpenAI, OpenAIError, RateLimitError, omit
from openai.types.responses import (
    EasyInputMessageParam,
    FunctionToolParam,
    Response,
    ResponseFunctionToolCall,
    ResponseInputItemParam,
    ResponseOutputMessage,
    ResponseOutputRefusal,
    ResponseReasoningItem,
)
from openai.types.responses.response_input_param import AdditionalTools
from openai.types.responses.response_input_param import FunctionCallOutput as FunctionCallOutputParam
from pydantic import AliasPath, BaseModel, Field, NonNegativeInt, ValidationError

from mcnulty.model import (
    FunctionCall,
    FunctionCallOutput,
    Input,
    Message,
    Output,
    OutputText,
    Reasoning,
    Refusal,
    Reply,
    Request,
    RequestFailed,
    Respond,
    StopReason,
    ToolOffer,
    Usage,
    cut_off,
    decide,
    latest,
)
from mcnulty.providers.openai.provider import count_tokens
from mcnulty.tool import RUN, Tool


def tool_param(tool: Tool) -> FunctionToolParam:
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.parameters,
        "strict": True,
    }


TOOL_PARAM = tool_param(RUN)

RETRIES = 8
"""So a short outage does not end a long run: refused at once each time, a request fails after 30 to 40
seconds. A provider that never answers takes the SDK's 10 minutes each time, unless `--minutes` ends the
run."""


class UsageDetails(BaseModel, frozen=True, strict=True):
    reasoning_tokens: NonNegativeInt | None = Field(
        default=None, validation_alias=AliasPath("output_tokens_details", "reasoning_tokens")
    )


class TextDetails(BaseModel, frozen=True, strict=True):
    phase: Literal["commentary", "final_answer"] | None
    status: Literal["completed", "in_progress", "incomplete"] | None


class ReplyDetails(BaseModel, frozen=True):
    status: str | None
    service_tier: str | None
    error: str | None
    """Why the API failed or cut the reply."""
    unknown_output: tuple[str, ...] = ()
    """Output McNulty does not read, such as the type of an item. Any makes the turn an error."""


def item_param(item: Input) -> ResponseInputItemParam:
    match item:
        case Message():
            return EasyInputMessageParam(type="message", role="user", content=item.content)
        case FunctionCallOutput():
            return FunctionCallOutputParam(
                type="function_call_output", call_id=item.call_id, output=item.output
            )
        case ToolOffer():
            # Changing `tools` instead would lose the cache, and newer models would drop their reasoning.
            return AdditionalTools(type="additional_tools", role="developer", tools=[tool_param(item.tool)])


def text_details(message: ResponseOutputMessage):
    """None for a phase or status McNulty does not know, because the SDK does not validate replies."""
    try:
        return TextDetails(phase=message.phase, status=message.status)
    except ValidationError:
        return None


def outputs(response: Response):
    """The items McNulty reads, and what it does not read."""
    found: list[Output] = []
    unknown: list[str] = []
    for item in response.output:
        match item:
            case ResponseReasoningItem():
                # Raw reasoning stays private; only the summary is returned.
                if text := "\n\n".join(part.text for part in item.summary):
                    found.append(Reasoning(text=text))
            case ResponseFunctionToolCall():
                found.append(FunctionCall(call_id=item.call_id, name=item.name, arguments=item.arguments))
            case ResponseOutputMessage():
                details = text_details(item)
                if details is None:
                    unknown.append(f"message in phase {item.phase!r}, status {item.status!r}")
                for part in item.content:
                    # The SDK reads a part of an unknown type as one of the two it knows.
                    kind = str(part.type)
                    if isinstance(part, ResponseOutputRefusal):
                        found.append(Refusal(text=part.refusal))
                    elif kind == "output_text":
                        found.append(OutputText(text=part.text, details=details))
                    else:
                        unknown.append(f"{kind} in a message")
            case _:
                unknown.append(item.type)
    return tuple(found), tuple(unknown)


def details_of(item: Output):
    """None for an item that is not text."""
    if isinstance(item, OutputText) and isinstance(item.details, TextDetails):
        return item.details
    return None


def completed_result(output: tuple[Output, ...], offered: Tool | None):
    # Keep every part in the trace, but only finished answer text can become the report.
    items = [(item, details_of(item)) for item in output]
    final = any(text and text.phase == "final_answer" for _, text in items)
    kept = [
        (item, text)
        for item, text in items
        if text is None or text.phase == "final_answer" or (text.phase is None and not final)
    ]
    if any(text and text.status != "completed" for _, text in kept):
        return cut_off(output)
    return decide(tuple(item for item, _ in kept), offered)


def usage_of(response: Response):
    if response.usage is None:
        return None
    usage = response.usage.model_dump()
    try:
        return Usage(tokens=count_tokens(usage), details=UsageDetails.model_validate(usage))
    except ValueError:
        return None


def send(client: OpenAI, request: Request):
    previous, inputs = latest(request.conversation)
    offered = request.offered
    response = client.responses.create(
        model=request.model,
        instructions=request.instructions,
        tools=[TOOL_PARAM],
        input=[item_param(item) for item in inputs],
        previous_response_id=previous.id if previous else None,
        tool_choice={"type": "function", "name": offered.name} if offered else omit,
        parallel_tool_calls=False,
        reasoning={"effort": request.effort.value, "summary": "auto"},
        max_output_tokens=request.max_output_tokens,
        # Flex and priority tiers are priced differently.
        service_tier="default",
    )
    # The SDK does not validate replies, so fields can be missing.
    if response.output is None:  # pyright: ignore[reportUnnecessaryComparison]
        message = f"the reply holds no output: {response.error}"
        raise RequestFailed(message)
    usage = usage_of(response)
    output, unknown = outputs(response)
    cut = response.incomplete_details and response.incomplete_details.reason
    # Without valid usage the reply cannot be charged, so the run ends.
    readable = usage is not None and not unknown
    match response.status:
        case "completed" if readable:
            result = completed_result(output, offered)
        case "incomplete" if readable and cut == "max_output_tokens":
            result = cut_off(output)
        case "incomplete":
            result = StopReason.INCOMPLETE
        case _:
            result = StopReason.ERROR
    return Reply(
        id=response.id,
        model=response.model,
        output=output,
        usage=usage,
        result=result,
        details=ReplyDetails(
            status=response.status,
            service_tier=response.service_tier,
            error=response.error.message if response.error else cut,
            unknown_output=unknown,
        ),
    )


def respond(client: OpenAI, request: Request):
    try:
        return send(client, request)
    except OpenAIError as error:
        match error:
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
