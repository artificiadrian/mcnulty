"""Providers, models and prices that McNulty and Bench's model proxy both use, and how to count a reply's
usage and cost. Prices are in billionths of a USD per token, so a budget adds up exactly."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import assert_never

from pydantic import BaseModel, NonNegativeInt, model_validator


class Api(StrEnum):
    RESPONSES = "responses"
    CHAT = "chat"


@dataclass(frozen=True, slots=True)
class Pricing:
    prices: tuple[int, int, int, int]
    """Billionths of a USD per token: input, cached input, cache write, output."""
    long_context: int | None = None
    """Input tokens above which input costs 2x and output 1.5x."""


@dataclass(frozen=True, slots=True)
class Provider:
    base_url: str
    """API base URL, the one each path in `paths` hangs off."""
    key_variable: str
    url_variable: str
    """Holds an API base URL. In Bench's environment it overrides `base_url`; in the harness it points at
    the proxy."""
    paths: Mapping[str, Api]
    """Allowed paths under the API base URL."""
    models: Mapping[str, Pricing]
    """Keyed by the provider's model name."""


class ProviderName(StrEnum):
    OPENAI = "openai"
    GROQ = "groq"


PROVIDERS = {
    ProviderName.OPENAI: Provider(
        base_url="https://api.openai.com/v1",
        key_variable="OPENAI_API_KEY",
        url_variable="OPENAI_BASE_URL",
        paths={"/responses": Api.RESPONSES},
        # Cache writes at the default 30-minute retention. McNulty does not ask for longer.
        models={"gpt-6-luna": Pricing((100, 10, 125, 500), long_context=272_000)},
    ),
    ProviderName.GROQ: Provider(
        base_url="https://api.groq.com/openai/v1",
        key_variable="GROQ_API_KEY",
        url_variable="GROQ_BASE_URL",
        paths={"/chat/completions": Api.CHAT},
        # No cache writes, so the write price equals the input price.
        models={"openai/gpt-oss-120b": Pricing((150, 75, 150, 600))},
    ),
}


def model_ids():
    """`<provider>/<model>`. The model part may contain slashes."""
    return [f"{name}/{model}" for name, provider in PROVIDERS.items() for model in provider.models]


class Tokens(BaseModel, frozen=True, strict=True):
    inputs: NonNegativeInt
    cached: NonNegativeInt
    written: NonNegativeInt
    outputs: NonNegativeInt
    """Includes reasoning tokens."""

    @model_validator(mode="after")
    def check_cache(self):
        if self.cached + self.written > self.inputs:
            message = f"{self.cached} cached and {self.written} written of {self.inputs} input tokens"
            raise ValueError(message)
        return self


class Details(BaseModel, frozen=True, strict=True):
    # Missing or null cache counts mean zero. Groq sends null.
    cached_tokens: int | None = None
    cache_write_tokens: int | None = None


class ResponsesUsage(BaseModel, frozen=True, strict=True):
    input_tokens: int
    output_tokens: int
    input_tokens_details: Details | None = None


class ChatUsage(BaseModel, frozen=True, strict=True):
    prompt_tokens: int
    completion_tokens: int
    prompt_tokens_details: Details | None = None


def tokens(inputs: int, outputs: int, details: Details | None):
    return Tokens(
        inputs=inputs,
        outputs=outputs,
        cached=(details and details.cached_tokens) or 0,
        written=(details and details.cache_write_tokens) or 0,
    )


def count_tokens(api: Api, usage: object):
    """Read the same counts from an SDK reply or the proxy's JSON at the API boundary."""
    match api:
        case Api.RESPONSES:
            parsed = ResponsesUsage.model_validate(usage, from_attributes=True)
            return tokens(parsed.input_tokens, parsed.output_tokens, parsed.input_tokens_details)
        case Api.CHAT:
            chat = ChatUsage.model_validate(usage, from_attributes=True)
            return tokens(chat.prompt_tokens, chat.completion_tokens, chat.prompt_tokens_details)
        case _:
            assert_never(api)


def cost(terms: Pricing, tokens: Tokens):
    """Billionths of a USD."""
    input_rate, cached_rate, write_rate, output_rate = terms.prices
    fresh = tokens.inputs - tokens.cached - tokens.written
    input_cost = input_rate * fresh + cached_rate * tokens.cached + write_rate * tokens.written
    if terms.long_context is not None and tokens.inputs > terms.long_context:
        return 2 * input_cost + tokens.outputs * output_rate * 3 // 2
    return input_cost + tokens.outputs * output_rate
