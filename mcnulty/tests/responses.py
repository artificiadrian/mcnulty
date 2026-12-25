from collections.abc import Generator, Mapping
from contextlib import contextmanager
from functools import partial

import httpx2
from openai import OpenAI
from pydantic import BaseModel

from mcnulty.model import Respond
from mcnulty.providers.deepinfra import client as deepinfra
from mcnulty.providers.openai import client as openai
from mcnulty.providers.registry import PROVIDERS
from mcnulty.providers.selection import default_selections, select

CHOICES = default_selections(PROVIDERS)
MODEL = select(CHOICES, "openai/gpt-6-luna")
GPT_OSS = select(CHOICES, "deepinfra/openai/gpt-oss-120b")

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
    name="run",
    arguments='{"code":"print(42)","timeout":null}',
)
MESSAGE = dict(
    type="message", role="assistant", status="completed", content=[dict(type="output_text", text="42")]
)
INVALID_USAGE = USAGE | {"input_tokens_details": {"cached_tokens": 90, "cache_write_tokens": 11}}


class OpenAIRequest(BaseModel, frozen=True):
    instructions: str
    model: str
    parallel_tool_calls: bool
    tools: tuple[dict[str, object], ...]
    reasoning: dict[str, str]
    max_output_tokens: int
    previous_response_id: str | None = None
    service_tier: str | None = None
    input: tuple[dict[str, str], ...]


def openai_client(*turns: dict[str, object], sent: list[OpenAIRequest] | None = None):
    """OpenAI client whose fake API answers request n with turns[n] merged into a completed response."""
    replies = iter(turns)

    def respond(request: httpx2.Request):
        assert request.url.path.endswith("/responses")
        body = OpenAIRequest.model_validate_json(request.content)
        if sent is not None:
            sent.append(body)
        assert body.instructions.startswith("Work on the supplied task.")
        assert body.model == MODEL.model.name
        assert body.tools == (openai.TOOL_PARAM,)
        assert not body.parallel_tool_calls
        assert body.reasoning == {"effort": MODEL.effort, "summary": "auto"}
        assert body.max_output_tokens == MODEL.model.max_output_tokens
        reply = dict(
            id="resp_test", model=MODEL.model.name, status="completed", object="response", usage=USAGE
        )
        return httpx2.Response(200, json=reply | next(replies))

    http = httpx2.Client(transport=httpx2.MockTransport(respond))
    return OpenAI(api_key="fixture", http_client=http, max_retries=0)


@contextmanager
def client_for(*turns: dict[str, object], sent: list[OpenAIRequest] | None = None) -> Generator[Respond]:
    with openai_client(*turns, sent=sent) as client:
        yield partial(openai.respond, client)


CHAT_USAGE = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110, "estimated_cost": 0.01}
CHAT_TOOL_CALL_ARGUMENTS = '{"code":"print(42)","timeout":null}'
CHAT_TOOL_CALL = {
    "id": "call_test",
    "type": "function",
    "function": {"name": "run", "arguments": CHAT_TOOL_CALL_ARGUMENTS},
}
CHAT_CALL = {"role": "assistant", "reasoning_content": "Multiply.", "tool_calls": [CHAT_TOOL_CALL]}
CHAT_MESSAGE = {"role": "assistant", "content": "42"}


def chat(message: Mapping[str, object], finish_reason: str = "stop", **changes: object) -> dict[str, object]:
    """Chat completion fields with one choice."""
    return {"choices": [{"index": 0, "finish_reason": finish_reason, "message": message}]} | changes


class ChatRequest(BaseModel, frozen=True):
    model: str
    messages: tuple[dict[str, object], ...]
    tools: tuple[dict[str, object], ...]
    parallel_tool_calls: bool
    reasoning_effort: str
    max_tokens: int


def chat_client(handle: httpx2.MockTransport):
    http = httpx2.Client(transport=handle)
    return OpenAI(
        api_key="fixture", base_url="http://proxy.invalid/v1/openai", http_client=http, max_retries=0
    )


@contextmanager
def chat_client_for(
    *turns: dict[str, object] | httpx2.Response, sent: list[ChatRequest] | None = None
) -> Generator[Respond]:
    """Each turn is a completion's fields or a whole response, such as an error."""
    replies = iter(turns)

    def respond(request: httpx2.Request):
        assert request.url.path == "/v1/openai/chat/completions"
        body = ChatRequest.model_validate_json(request.content)
        if sent is not None:
            sent.append(body)
        assert body.messages[0]["role"] == "system"
        assert body.model == GPT_OSS.model.name
        assert body.tools == (deepinfra.TOOL_PARAM,)
        assert not body.parallel_tool_calls
        assert body.reasoning_effort == GPT_OSS.effort
        assert body.max_tokens == GPT_OSS.model.max_output_tokens
        reply = dict(
            id="chatcmpl_test", object="chat.completion", created=0,
            model=GPT_OSS.model.name, usage=CHAT_USAGE,
        )  # fmt: skip
        turn = next(replies)
        return turn if isinstance(turn, httpx2.Response) else httpx2.Response(200, json=reply | turn)

    with chat_client(httpx2.MockTransport(respond)) as client:
        yield partial(deepinfra.respond, client)
