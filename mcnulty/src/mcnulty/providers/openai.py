"""OpenAI Responses API. The server stores the conversation, so each request sends only new inputs plus
`previous_response_id`."""

from collections.abc import Generator
from contextlib import contextmanager
from functools import partial
from typing import Literal, TypeIs, get_args

from catalog import Api, count_tokens
from openai import BadRequestError, OpenAI, RateLimitError
from openai.types.responses import (
    EasyInputMessageParam,
    FunctionToolParam,
    Response,
    ResponseFunctionToolCall,
    ResponseInputItemParam,
    ResponseOutputMessage,
    ResponseOutputRefusal,
    ResponseOutputText,
    ResponseReasoningItem,
)
from openai.types.responses.response_input_param import FunctionCallOutput as FunctionCallOutputParam
from pydantic import BaseModel, NonNegativeInt

from mcnulty.model import (
    TOOLS,
    ContextFull,
    Failure,
    FunctionCall,
    FunctionCallOutput,
    Input,
    Message,
    Output,
    OutputText,
    Provider,
    QuotaExhausted,
    Reasoning,
    Refusal,
    Reply,
    Request,
    Respond,
    Terms,
    Tool,
    Usage,
    cut_off,
    decide,
    latest,
    unanswered,
)


def tool_param(tool: Tool) -> FunctionToolParam:
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.parameters,
        "strict": True,
    }


TOOL_PARAMS: tuple[FunctionToolParam, ...] = tuple(tool_param(tool) for tool in TOOLS)

# ReasoningEffort without None. Pyright checks it against the SDK where it is passed.
Effort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]


def is_effort(effort: str) -> TypeIs[Effort]:
    return effort in get_args(Effort)


class UsageDetails(BaseModel, frozen=True, strict=True):
    reasoning_tokens: NonNegativeInt


class TextDetails(BaseModel, frozen=True, strict=True):
    phase: Literal["commentary", "final_answer"] | None
    status: Literal["completed", "in_progress", "incomplete"] | None


class ReplyDetails(BaseModel, frozen=True):
    status: str | None
    service_tier: str | None
    unknown_output: tuple[str, ...] = ()
    """Types of output items McNulty does not read. Any makes the turn an error."""


def item_param(item: Input) -> ResponseInputItemParam:
    match item:
        case Message():
            return EasyInputMessageParam(type="message", role="user", content=item.content)
        case FunctionCallOutput():
            return FunctionCallOutputParam(
                type="function_call_output", call_id=item.call_id, output=item.output
            )


def outputs(response: Response):
    """The items McNulty reads, and the types of any others."""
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
                for part in item.content:
                    match part:
                        case ResponseOutputText():
                            details = TextDetails(phase=item.phase, status=item.status)
                            found.append(OutputText(text=part.text, details=details))
                        case ResponseOutputRefusal():
                            found.append(Refusal(text=part.refusal))
            case _:
                unknown.append(item.type)
    return tuple(found), tuple(unknown)


def text_details(item: Output):
    """None for an item that is not text."""
    if isinstance(item, OutputText) and isinstance(item.details, TextDetails):
        return item.details
    return None


def completed_result(output: tuple[Output, ...]):
    # Keep every part in the trace, but only finished answer text can become the report.
    items = [(item, text_details(item)) for item in output]
    final = any(text and text.phase == "final_answer" for _, text in items)
    kept = [
        (item, text)
        for item, text in items
        if text is None or text.phase == "final_answer" or (text.phase is None and not final)
    ]
    if any(text and text.status != "completed" for _, text in kept):
        return cut_off(output)
    selected = tuple(item for item, _ in kept)
    if not selected and output:
        return unanswered(Failure.INCOMPLETE)
    return decide(selected)


def usage_of(response: Response):
    if response.usage is None:
        return None
    usage = response.usage
    try:
        return Usage(
            tokens=count_tokens(Api.RESPONSES, usage.model_dump()),
            details=UsageDetails(reasoning_tokens=usage.output_tokens_details.reasoning_tokens),
        )
    except ValueError:
        return None


def send(client: OpenAI, request: Request):
    if not is_effort(request.effort):
        message = f"OpenAI does not accept effort {request.effort!r}"
        raise ValueError(message)
    previous, inputs = latest(request.conversation)
    response = client.responses.create(
        model=request.model,
        instructions=request.instructions,
        tools=list(TOOL_PARAMS),
        input=[item_param(item) for item in inputs],
        previous_response_id=previous.id if previous else None,
        parallel_tool_calls=False,
        reasoning={"effort": request.effort, "summary": "auto"},
        max_output_tokens=request.max_output_tokens,
        # Flex and priority tiers are priced differently.
        service_tier="default",
    )
    usage = usage_of(response)
    output, unknown = outputs(response)
    limited = response.incomplete_details and response.incomplete_details.reason == "max_output_tokens"
    if response.status == "incomplete" and not (limited and usage and not unknown):
        result = Failure.INCOMPLETE
    elif response.status == "incomplete":
        result = cut_off(output)
    elif response.status != "completed" or usage is None or unknown:
        result = Failure.ERROR
    else:
        result = completed_result(output)
    return Reply(
        id=response.id,
        model=response.model,
        output=output,
        usage=usage,
        result=result,
        details=ReplyDetails(
            status=response.status, service_tier=response.service_tier, unknown_output=unknown
        ),
    )


def respond(client: OpenAI, request: Request):
    try:
        return send(client, request)
    except RateLimitError as error:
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


PROVIDER = Provider(
    models={
        # High effort: at medium it reasoned little before each call and guessed instead of testing.
        "gpt-6-luna": Terms(128_000, ("none", "minimal", "low", "medium", "high", "xhigh", "max"), "high")
    },
    connect=connect,
)
