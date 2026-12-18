import httpx2
from openai import OpenAI
from pydantic import BaseModel

from mcnulty.model import TOOL, Model

MODEL = Model()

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
        summary = {"summary": "auto"} if model.terms.openai else {}
        assert body.reasoning == {"effort": "medium"} | summary
        assert body.max_output_tokens == model.terms.max_output_tokens
        reply = dict(id="resp_test", model=model.name, status="completed", object="response", usage=USAGE)
        return httpx2.Response(200, json=reply | next(replies))

    http = httpx2.Client(transport=httpx2.MockTransport(respond))
    return OpenAI(api_key="fixture", http_client=http, max_retries=0)
