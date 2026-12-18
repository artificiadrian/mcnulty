"""OpenAI through its Responses API, which keeps the conversation, so each request sends only what is new."""

from openai import BadRequestError, OpenAI, RateLimitError
from openai.types.responses import EasyInputMessageParam, FunctionToolParam, Response, ResponseInputItemParam
from openai.types.responses.response_input_param import FunctionCallOutput as FunctionCallOutputParam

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
    Reply,
    Request,
    Terms,
    decide,
    latest,
    make_usage,
)

TOOL_PARAM: FunctionToolParam = {
    "type": "function",
    "name": TOOL.name,
    "description": TOOL.description,
    "parameters": TOOL.parameters,
    "strict": True,
}


def item_param(item: Input) -> ResponseInputItemParam:
    match item:
        case Message():
            return EasyInputMessageParam(type="message", role="user", content=item.content)
        case FunctionCallOutput():
            return FunctionCallOutputParam(
                type="function_call_output", call_id=item.call_id, output=item.output
            )


def outputs(response: Response):
    for item in response.output:
        if item.type == "reasoning":
            # OpenAI keeps the reasoning itself private and sends a summary when it has one.
            if text := "\n\n".join(part.text for part in item.summary):
                yield Reasoning(text=text)
        elif item.type == "function_call":
            yield FunctionCall(call_id=item.call_id, name=item.name, arguments=item.arguments)
        elif item.type == "message":
            for part in item.content:
                yield OutputText(text=part.text) if part.type == "output_text" else Refusal(text=part.refusal)


def send(client: OpenAI, request: Request):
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
        # Flex or priority processing would change the price.
        service_tier="default",
    )
    usage = None
    if response.usage:
        details = response.usage.input_tokens_details
        written: int | None = getattr(details, "cache_write_tokens", None)
        usage = make_usage(
            response.usage.input_tokens, details.cached_tokens, written, response.usage.output_tokens
        )
    output: tuple[Output, ...] = tuple(outputs(response))
    if response.status == "incomplete":
        result = Failure.INCOMPLETE
    elif response.status != "completed" or usage is None:
        result = Failure.ERROR
    else:
        result = decide(output)
    return Reply(id=response.id, model=response.model, output=output, usage=usage, result=result)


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


PROVIDER = Provider(
    base_url="https://api.openai.com/v1",
    key_variable="OPENAI_API_KEY",
    models={"gpt-6-luna": Terms(128_000, (0.10, 0.01, 0.125, 0.50), long_context=272_000)},
    respond=respond,
)
