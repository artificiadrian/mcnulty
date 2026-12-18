from collections.abc import Mapping

import httpx2
from openai import OpenAI
from pydantic import BaseModel

from mcnulty.model import CHAT_TOOL, TOOL, Model, ModelName

MODEL = Model()
GROQ = Model(name=ModelName.GPT_OSS_120B)

USAGE = {
    "input_tokens": 100,
    "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10},
    "output_tokens": 10,
    "output_tokens_details": {"reasoning_tokens": 2},
    "total_tokens": 110,
}


CALL = dict(
    type="function_call",
    call_id="call_test",
    name="run_python",
    arguments='{"code":"print(42)","timeout":null}',
)
MESSAGE = dict(type="message", role="assistant", content=[dict(type="output_text", text="42")])
INVALID_USAGE = USAGE | {"input_tokens_details": {"cached_tokens": 90, "cache_write_tokens": 11}}


class Request(BaseModel, frozen=True):
    instructions: str
    model: str
    parallel_tool_calls: bool
    tools: tuple[dict[str, object], ...]
    reasoning: dict[str, str]
    max_output_tokens: int
    previous_response_id: str | None = None
    service_tier: str | None = None
    input: str | tuple[dict[str, str], ...]


def client_for(*turns: dict[str, object], model: Model = MODEL, sent: list[Request] | None = None):
    replies = iter(turns)

    def respond(request: httpx2.Request):
        assert request.url.path.endswith("/responses")
        body = Request.model_validate_json(request.content)
        if sent is not None:
            sent.append(body)
        assert body.instructions.startswith("Work on the supplied task.")
        assert body.model == model.name
        assert body.tools == (TOOL,)
        assert not body.parallel_tool_calls
        assert body.reasoning == {"effort": "medium", "summary": "auto"}
        assert body.max_output_tokens == model.terms.max_output_tokens
        reply = dict(id="resp_test", model=model.name, status="completed", object="response", usage=USAGE)
        return httpx2.Response(200, json=reply | next(replies))

    http = httpx2.Client(transport=httpx2.MockTransport(respond))
    return OpenAI(api_key="fixture", http_client=http, max_retries=0)


CHAT_USAGE = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
CHAT_TOOL_CALL = {
    "id": "call_test",
    "type": "function",
    "function": {"name": "run_python", "arguments": '{"code":"print(42)","timeout":null}'},
}
CHAT_CALL = {"role": "assistant", "reasoning": "Multiply.", "tool_calls": [CHAT_TOOL_CALL]}
CHAT_MESSAGE = {"role": "assistant", "content": "42"}


def chat(message: Mapping[str, object], finish_reason: str = "stop", **changes: object) -> dict[str, object]:
    """One chat completion's fields: the message, why it finished and any changed field."""
    return {"choices": [{"index": 0, "finish_reason": finish_reason, "message": message}]} | changes


class ChatRequest(BaseModel, frozen=True):
    model: str
    messages: tuple[dict[str, object], ...]
    tools: tuple[dict[str, object], ...]
    parallel_tool_calls: bool
    reasoning_effort: str
    max_completion_tokens: int


def chat_client_for(*turns: dict[str, object], sent: list[ChatRequest] | None = None):
    replies = iter(turns)

    def respond(request: httpx2.Request):
        assert request.url.path.endswith("/chat/completions")
        body = ChatRequest.model_validate_json(request.content)
        if sent is not None:
            sent.append(body)
        assert body.messages[0]["role"] == "system"
        assert body.model == GROQ.name
        assert body.tools == (CHAT_TOOL,)
        assert not body.parallel_tool_calls
        assert body.reasoning_effort == "medium"
        assert body.max_completion_tokens == GROQ.terms.max_output_tokens
        reply = dict(
            id="chatcmpl_test", object="chat.completion", created=0, model=GROQ.name, usage=CHAT_USAGE
        )
        return httpx2.Response(200, json=reply | next(replies))

    http = httpx2.Client(transport=httpx2.MockTransport(respond))
    return OpenAI(api_key="fixture", http_client=http, max_retries=0)
