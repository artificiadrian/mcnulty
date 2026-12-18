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
    ResponseReasoningItem,
)
from openai.types.responses.response_input_param import FunctionCallOutput as FunctionCallOutputParam
from pydantic import NonNegativeInt

from mcnulty import model
from mcnulty.interpreter.tool import TOOL
from mcnulty.model import (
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
    Request,
    Respond,
    Terms,
    decide,
    latest,
)

TOOL_PARAM: FunctionToolParam = {
    "type": "function",
    "name": TOOL.name,
    "description": TOOL.description,
    "parameters": TOOL.parameters,
    "strict": True,
}

# ReasoningEffort without None. Pyright checks it against the SDK where it is passed.
Effort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]


def is_effort(effort: str) -> TypeIs[Effort]:
    return effort in get_args(Effort)


class Usage(model.Usage, frozen=True):
    reasoning_tokens: NonNegativeInt | None


class Reply(model.Reply, frozen=True):
    status: str | None
    service_tier: str | None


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
            case ResponseReasoningItem(type="reasoning", summary=list()):
                # Raw reasoning stays private; only the summary is returned.
                summary: list[str] = []
                for entry in item.summary:
                    match entry:
                        case object(type="summary_text", text=str() as text):
                            summary.append(text)
                        case _:
                            unknown.append(model.unknown_type(entry))
                if text := "\n\n".join(summary):
                    found.append(Reasoning(text=text))
            case ResponseFunctionToolCall(
                type="function_call", call_id=str() as call_id, name=str() as name, arguments=str() as args
            ):
                found.append(FunctionCall(call_id=call_id, name=name, arguments=args))
            case ResponseOutputMessage(type="message", content=list()):
                for part in item.content:
                    match part:
                        case object(type="output_text", text=str() as text):
                            found.append(OutputText(text=text))
                        case object(type="refusal", refusal=str() as text):
                            found.append(Refusal(text=text))
                        case _:
                            unknown.append(model.unknown_type(part))
            case _:
                unknown.append(model.unknown_type(item))
    return tuple(found), tuple(unknown)


def usage_of(response: Response):
    if response.usage is None:
        return None
    usage = response.usage
    try:
        counted = count_tokens(Api.RESPONSES, usage)
    except ValueError:
        return None
    try:
        details = usage.output_tokens_details
        return Usage(counts=counted, reasoning_tokens=details.reasoning_tokens if details else None)
    except AttributeError, ValueError:
        # Invalid provider details fail the reply but leave the charge intact.
        return model.Usage(counts=counted)


def send(client: OpenAI, request: Request):
    if not is_effort(request.effort):
        message = f"OpenAI does not accept effort {request.effort!r}"
        raise ValueError(message)
    previous, inputs = latest(request.conversation)
    response = client.responses.create(
        model=request.model,
        instructions=request.instructions,
        tools=[TOOL_PARAM],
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
    if response.status == "incomplete":
        result = Failure.INCOMPLETE
    elif response.status != "completed" or not isinstance(usage, Usage) or unknown:
        result = Failure.ERROR
    else:
        result = decide(output)
    match response:
        case object(service_tier=str() | None):
            tier = response.service_tier
        case _:
            tier = None
            result = Failure.ERROR
    return Reply(
        id=response.id,
        model=response.model,
        output=output,
        usage=usage,
        result=result,
        status=response.status,
        service_tier=tier,
        unknown_output=unknown,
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
def connect() -> Generator[Respond]:
    # Reads OPENAI_API_KEY and OPENAI_BASE_URL.
    with OpenAI() as client:
        yield partial(respond, client)


PROVIDER = Provider(
    models={
        # High effort: at medium it reasoned little before each call and guessed instead of testing.
        "gpt-6-luna": Terms(128_000, ("none", "minimal", "low", "medium", "high", "xhigh", "max"), "high")
    },
    connect=connect,
)
