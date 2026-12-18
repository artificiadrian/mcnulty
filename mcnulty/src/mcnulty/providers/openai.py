"""OpenAI Responses API. The server stores the conversation, so each request sends only new inputs plus
`previous_response_id`."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Literal, TypeIs, get_args

from openai import BadRequestError, OpenAI, RateLimitError
from openai.types.responses import EasyInputMessageParam, FunctionToolParam, Response, ResponseInputItemParam
from openai.types.responses.response_input_param import FunctionCallOutput as FunctionCallOutputParam
from pydantic import NonNegativeInt, ValidationError

from mcnulty import model
from mcnulty.model import (
    TOOL,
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
    reasoning_tokens: NonNegativeInt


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


def outputs(response: Response) -> Iterator[Output]:
    for item in response.output:
        if item.type == "reasoning":
            # Raw reasoning stays private; only the summary is returned.
            if text := "\n\n".join(part.text for part in item.summary):
                yield Reasoning(text=text)
        elif item.type == "function_call":
            yield FunctionCall(call_id=item.call_id, name=item.name, arguments=item.arguments)
        elif item.type == "message":
            for part in item.content:
                yield OutputText(text=part.text) if part.type == "output_text" else Refusal(text=part.refusal)


def usage_of(response: Response):
    if response.usage is None:
        return None
    usage = response.usage
    try:
        return Usage(
            input_tokens=usage.input_tokens,
            cached_tokens=usage.input_tokens_details.cached_tokens,
            cache_write_tokens=usage.input_tokens_details.cache_write_tokens,
            output_tokens=usage.output_tokens,
            reasoning_tokens=usage.output_tokens_details.reasoning_tokens,
        )
    except ValidationError:
        return None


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
    output = tuple(outputs(response))
    if response.status == "incomplete":
        result = Failure.INCOMPLETE
    elif response.status != "completed" or usage is None:
        result = Failure.ERROR
    else:
        result = decide(output)
    return Reply(
        id=response.id,
        model=response.model,
        output=output,
        usage=usage,
        result=result,
        status=response.status,
        service_tier=response.service_tier,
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
    key_variable="OPENAI_API_KEY",
    models={
        "gpt-6-luna": Terms(
            128_000,
            (0.10, 0.01, 0.125, 0.50),
            ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
            long_context=272_000,
        )
    },
    connect=connect,
)
