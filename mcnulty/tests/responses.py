from collections.abc import Generator, Mapping
from contextlib import contextmanager
from functools import partial

import httpx
import httpx2
from groq import Groq
from openai import OpenAI
from pydantic import BaseModel

from mcnulty.model import Respond
from mcnulty.providers import Model, groq, openai

MODEL = Model()
GROQ = Model(id="groq/openai/gpt-oss-120b")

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
SHELL_CALL = dict(
    type="function_call",
    call_id="call_test",
    name="run_shell",
    arguments='{"command":"echo 42","timeout":null}',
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
        assert body.model == MODEL.name
        assert body.tools == openai.TOOL_PARAMS
        assert not body.parallel_tool_calls
        assert body.reasoning == {"effort": MODEL.effort, "summary": "auto"}
        assert body.max_output_tokens == MODEL.terms.max_output_tokens
        reply = dict(id="resp_test", model=MODEL.name, status="completed", object="response", usage=USAGE)
        return httpx2.Response(200, json=reply | next(replies))

    http = httpx2.Client(transport=httpx2.MockTransport(respond))
    return OpenAI(api_key="fixture", http_client=http, max_retries=0)


@contextmanager
def client_for(*turns: dict[str, object], sent: list[OpenAIRequest] | None = None) -> Generator[Respond]:
    with openai_client(*turns, sent=sent) as client:
        yield partial(openai.respond, client)


CHAT_USAGE = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110, "queue_time": 0.01}
CHAT_TOOL_CALL_ARGUMENTS = '{"code":"print(42)","timeout":null}'
CHAT_TOOL_CALL = {
    "id": "call_test",
    "type": "function",
    "function": {"name": "run_python", "arguments": CHAT_TOOL_CALL_ARGUMENTS},
}
CHAT_CALL = {"role": "assistant", "reasoning": "Multiply.", "tool_calls": [CHAT_TOOL_CALL]}
CHAT_SHELL_ARGUMENTS = '{"command":"echo 42","timeout":null}'
CHAT_SHELL_TOOL_CALL = {
    "id": "call_test",
    "type": "function",
    "function": {"name": "run_shell", "arguments": CHAT_SHELL_ARGUMENTS},
}
CHAT_SHELL_CALL = {"role": "assistant", "reasoning": "Run it.", "tool_calls": [CHAT_SHELL_TOOL_CALL]}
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
    max_completion_tokens: int


def groq_client(handle: httpx.MockTransport):
    return Groq(api_key="fixture", http_client=httpx.Client(transport=handle), max_retries=0)


@contextmanager
def chat_client_for(
    *turns: dict[str, object] | httpx.Response, sent: list[ChatRequest] | None = None
) -> Generator[Respond]:
    """Each turn is a completion's fields or a whole response, such as an error."""
    replies = iter(turns)

    def respond(request: httpx.Request):
        assert request.url.path == "/openai/v1/chat/completions"
        body = ChatRequest.model_validate_json(request.content)
        if sent is not None:
            sent.append(body)
        assert body.messages[0]["role"] == "system"
        assert body.model == GROQ.name
        assert body.tools == groq.TOOL_PARAMS
        assert not body.parallel_tool_calls
        assert body.reasoning_effort == GROQ.effort
        assert body.max_completion_tokens == GROQ.terms.max_output_tokens
        reply = dict(
            id="chatcmpl_test", object="chat.completion", created=0, model=GROQ.name, usage=CHAT_USAGE,
            x_groq={"id": "req_test"},
        )  # fmt: skip
        turn = next(replies)
        return turn if isinstance(turn, httpx.Response) else httpx.Response(200, json=reply | turn)

    with groq_client(httpx.MockTransport(respond)) as client:
        yield partial(groq.respond, client)
