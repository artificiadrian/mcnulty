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


@dataclass(frozen=True, slots=True, kw_only=True)
class Pricing:
    fresh: int
    cached: int
    written: int
    output: int
    max_output: int
    """Most output tokens in one reply, for a request that sets no limit of its own."""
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
    DEEPINFRA = "deepinfra"


PROVIDERS = {
    ProviderName.OPENAI: Provider(
        base_url="https://api.openai.com/v1",
        key_variable="OPENAI_API_KEY",
        url_variable="OPENAI_BASE_URL",
        paths={"/responses": Api.RESPONSES},
        # Cache writes at the default 30-minute retention. McNulty does not ask for longer.
        models={
            "gpt-6-luna": Pricing(
                fresh=100, cached=10, written=125, output=500, max_output=128_000, long_context=272_000
            )
        },
    ),
    ProviderName.DEEPINFRA: Provider(
        base_url="https://api.deepinfra.com/v1/openai",
        key_variable="DEEPINFRA_API_KEY",
        url_variable="DEEPINFRA_BASE_URL",
        paths={"/chat/completions": Api.CHAT},
        # Cache writes cost nothing extra, so the write price equals the input price.
        models={
            "openai/gpt-oss-120b": Pricing(fresh=37, cached=19, written=37, output=170, max_output=65_536),
            "Qwen/Qwen4-35B-A3B": Pricing(fresh=60, cached=3, written=60, output=360, max_output=65_536),
        },
    ),
}


def model_ids():
    """`<provider>/<model>`. The model part may contain slashes."""
    return [f"{name}/{model}" for name, provider in PROVIDERS.items() for model in provider.models]


HARNESS_MODEL_PATH = "/run/mcnulty/model.json"
"""Where Bench writes the harness's model access for an automated run, read once at startup in place of
environment variables so the agent's own shell cannot read the proxy address or token. McNulty deletes it
after reading and falls back to the environment when the file is absent, as in local or hand-started use."""


class ProxyAccess(BaseModel, frozen=True, strict=True):
    """How the harness reaches one provider through Bench's proxy."""

    base_url: str
    """The provider's API base URL on the proxy, with the provider's own base path."""
    key: str
    """The run token the proxy accepts, not a real provider key."""


class HarnessModel(BaseModel, frozen=True, strict=True):
    """Model access Bench hands the harness through `HARNESS_MODEL_PATH`, one entry per provider."""

    providers: Mapping[ProviderName, ProxyAccess]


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
    # Missing or null cache counts mean zero.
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
    fresh = tokens.inputs - tokens.cached - tokens.written
    input_cost = terms.fresh * fresh + terms.cached * tokens.cached + terms.written * tokens.written
    if terms.long_context is not None and tokens.inputs > terms.long_context:
        return 2 * input_cost + tokens.outputs * terms.output * 3 // 2
    return input_cost + tokens.outputs * terms.output
