from dataclasses import dataclass
from enum import StrEnum

from openai import OpenAI, RateLimitError
from openai.types.responses.function_tool_param import FunctionToolParam
from openai.types.responses.response import Response
from openai.types.responses.response_function_tool_call import ResponseFunctionToolCall
from openai.types.responses.response_input_param import FunctionCallOutput, ResponseInputParam
from openai.types.shared import ReasoningEffort
from pydantic import BaseModel, NonNegativeInt, ValidationError, field_validator, model_validator

from mcnulty.worker import Script


@dataclass(frozen=True, slots=True)
class Terms:
    """What OpenAI publishes about a model."""

    max_output_tokens: int
    """The most one response may use. Reasoning counts toward it, and can use tens of thousands of tokens."""
    prices: tuple[float, float, float, float]
    """Standard US dollars per million tokens: input, cached input, cache write and output."""
    long_context: int
    """Above this many input tokens a response costs twice the input rates and 1.5 times the output."""


MODELS = {"gpt-6-luna": Terms(128_000, (0.10, 0.01, 0.125, 0.50), 272_000)}


class Model(BaseModel, frozen=True, strict=True):
    name: str = "gpt-6-luna"
    effort: ReasoningEffort = "medium"

    @field_validator("name")
    @classmethod
    def check_name(cls, name: str):
        if name not in MODELS:
            message = f"unknown model, use one of {', '.join(MODELS)}"
            raise ValueError(message)
        return name

    @property
    def terms(self):
        return MODELS[self.name]


TOOL: FunctionToolParam = {
    "type": "function",
    "name": "run_python",
    "description": "Run Python code in the task's persistent interpreter and return its combined output.",
    "parameters": Script.model_json_schema(),
    "strict": True,
}


@dataclass(frozen=True, slots=True)
class Call:
    response_id: str
    call_id: str
    script: Script


@dataclass(frozen=True, slots=True)
class Request:
    inputs: str | tuple[FunctionCallOutput]
    previous: str | None = None


@dataclass(frozen=True, slots=True)
class Answer:
    text: str


class Usage(BaseModel, frozen=True, strict=True):
    input_tokens: NonNegativeInt
    cached_tokens: NonNegativeInt
    cache_write_tokens: NonNegativeInt
    output_tokens: NonNegativeInt

    @model_validator(mode="after")
    def check_cache(self):
        if self.cached_tokens + self.cache_write_tokens > self.input_tokens:
            raise ValueError("cache_tokens")
        return self

    @property
    def tokens(self):
        """Input and output tokens. Output includes reasoning."""
        return self.input_tokens + self.output_tokens

    def usd(self, terms: Terms):
        """The response's cost at standard prices."""
        input_rate, cached_rate, write_rate, output_rate = terms.prices
        fresh = self.input_tokens - self.cached_tokens - self.cache_write_tokens
        inputs = fresh * input_rate + self.cached_tokens * cached_rate + self.cache_write_tokens * write_rate
        outputs = self.output_tokens * output_rate
        if self.input_tokens > terms.long_context:
            return (2 * inputs + 1.5 * outputs) / 1e6
        return (inputs + outputs) / 1e6


class QuotaExhausted(Exception):
    """The API refused a request because the key's credit or the caller's budget is spent."""


class Failure(StrEnum):
    INVALID_ARGUMENTS = "invalid_arguments"
    REFUSAL = "refusal"
    INCOMPLETE = "incomplete"
    ERROR = "error"


def parse_usage(response: Response):
    usage = response.usage
    if usage is None:
        return None
    try:
        return Usage(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_tokens=usage.input_tokens_details.cached_tokens,
            cache_write_tokens=usage.input_tokens_details.cache_write_tokens,
        )
    except AttributeError, ValidationError:
        return None


def parse_reply(response: Response) -> Call | Answer | Failure:
    if response.status == "incomplete":
        return Failure.INCOMPLETE
    if response.status != "completed":
        return Failure.ERROR
    calls: list[ResponseFunctionToolCall] = []
    for item in response.output:
        if item.type == "message" and any(part.type == "refusal" for part in item.content):
            return Failure.REFUSAL
        if item.type == "function_call":
            calls.append(item)
    if not calls:
        return Answer(response.output_text) if response.output_text.strip() else Failure.ERROR
    if len(calls) != 1 or calls[0].name != TOOL["name"] or not calls[0].call_id or not response.id:
        return Failure.ERROR
    try:
        script = Script.model_validate_json(calls[0].arguments)
    except ValidationError:
        return Failure.INVALID_ARGUMENTS
    return Call(response.id, calls[0].call_id, script)


@dataclass(frozen=True, slots=True)
class Reply:
    id: str
    model: str
    status: str | None
    output: tuple[dict[str, object], ...]
    usage: Usage | None
    raw_usage: dict[str, object] | None
    result: Call | Answer | Failure


def follow_up(call: Call, output: str):
    item = FunctionCallOutput(type="function_call_output", call_id=call.call_id, output=output)
    return Request((item,), call.response_id)


def respond(client: OpenAI, model: Model, instructions: str, request: Request):
    inputs: ResponseInputParam | str = (
        request.inputs if isinstance(request.inputs, str) else [*request.inputs]
    )
    try:
        response = client.responses.create(
            model=model.name,
            instructions=instructions,
            tools=[TOOL],
            input=inputs,
            previous_response_id=request.previous,
            parallel_tool_calls=False,
            reasoning={"effort": model.effort, "summary": "auto"},
            max_output_tokens=model.terms.max_output_tokens,
            service_tier="default",
        )
    except RateLimitError as error:
        if error.code == "insufficient_quota":
            raise QuotaExhausted from error
        raise
    usage = parse_usage(response)
    return Reply(
        id=response.id,
        model=response.model,
        status=response.status,
        output=tuple(item.model_dump(mode="json") for item in response.output),
        raw_usage=response.usage.model_dump(mode="json") if response.usage else None,
        usage=usage,
        result=parse_reply(response) if usage else Failure.ERROR,
    )
