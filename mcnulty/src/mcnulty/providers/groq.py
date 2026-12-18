"""Groq through Chat Completions, which keeps nothing, so each request resends the whole conversation.

Groq's Responses API keeps no conversation either and rejects reasoning summaries, while Chat Completions
returns the model's whole reasoning.
"""

from collections.abc import Iterator

from openai import BadRequestError, OpenAI, RateLimitError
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

from mcnulty.model import (
    TOOL,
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
    Refusal,
    Reply,
    Request,
    Terms,
    decide,
    make_usage,
)

TOOL_PARAM: ChatCompletionFunctionToolParam = {
    "type": "function",
    "function": {
        "name": TOOL.name,
        "description": TOOL.description,
        "parameters": TOOL.parameters,
        "strict": True,
    },
}


class AssistantMessage(ChatCompletionAssistantMessageParam, total=False):
    reasoning: str
    """Groq's own field. Sent back, it keeps the model's train of thought across its tool calls."""


def assistant_message(reply: Reply):
    message = AssistantMessage(role="assistant")
    if text := "".join(item.text for item in reply.output if isinstance(item, OutputText)):
        message["content"] = text
    if reasoning := "\n\n".join(item.text for item in reply.output if isinstance(item, Reasoning)):
        message["reasoning"] = reasoning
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
        reasoning: object = getattr(message, "reasoning", None)
        if isinstance(reasoning, str) and reasoning:
            yield Reasoning(text=reasoning)
        for call in message.tool_calls or []:
            if call.type == "function":
                yield FunctionCall(
                    call_id=call.id, name=call.function.name, arguments=call.function.arguments
                )
        if message.content:
            yield OutputText(text=message.content)
        if message.refusal:
            yield Refusal(text=message.refusal)


def send(client: OpenAI, request: Request):
    completion = client.chat.completions.create(
        model=request.model,
        messages=list(messages(request.instructions, request.conversation)),
        tools=[TOOL_PARAM],
        parallel_tool_calls=False,
        reasoning_effort=request.effort,
        max_completion_tokens=request.max_output_tokens,
    )
    usage = None
    if completion.usage:
        details = completion.usage.prompt_tokens_details
        cached = details.cached_tokens if details else None
        usage = make_usage(completion.usage.prompt_tokens, cached, None, completion.usage.completion_tokens)
    output = tuple(outputs(completion))
    finish = [choice.finish_reason for choice in completion.choices]
    calls = [call for choice in completion.choices for call in choice.message.tool_calls or []]
    if finish == ["length"]:
        result = Failure.INCOMPLETE
    elif finish == ["content_filter"]:
        result = Failure.REFUSAL
    elif len(finish) != 1 or usage is None or any(call.type != "function" for call in calls):
        result = Failure.ERROR
    else:
        result = decide(output)
    return Reply(id=completion.id, model=completion.model, output=output, usage=usage, result=result)


def respond(client: OpenAI, request: Request):
    try:
        return send(client, request)
    except RateLimitError as error:
        # Bench's proxy answers a spent budget with OpenAI's code, whatever the provider.
        if error.code == "insufficient_quota":
            raise QuotaExhausted from error
        raise
    except BadRequestError as error:
        # Groq names no code for a full context, only the field and this message.
        if error.param == "messages" and "reduce the length" in error.message:
            raise ContextFull from error
        raise


PROVIDER = Provider(
    base_url="https://api.groq.com/openai/v1",
    key_variable="GROQ_API_KEY",
    # Groq accepts at most 65,536 output tokens, and reports no cache writes, so the write rate is the
    # input rate.
    models={"openai/gpt-oss-120b": Terms(65_536, (0.15, 0.075, 0.15, 0.60))},
    respond=respond,
)
