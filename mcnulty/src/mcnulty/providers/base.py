"""What each provider declares about itself, and what a reply costs. Bench's model proxy reads these records
beside the real key, so neither this module nor a `provider.py` imports an SDK or the agent. Prices are in
billionths of a USD per token, so a budget adds up exactly."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, NonNegativeInt, model_validator


class ProviderName(StrEnum):
    OPENAI = "openai"
    DEEPINFRA = "deepinfra"


class Api(StrEnum):
    RESPONSES = "responses"
    CHAT = "chat"


class Effort(StrEnum):
    """How much a model reasons before it answers."""

    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"
    MAX = "max"


@dataclass(frozen=True, slots=True, kw_only=True)
class Rates:
    fresh: int
    cached: int
    written: int
    output: int


@dataclass(frozen=True, slots=True, kw_only=True)
class LongContext(Rates):
    """The rates of a whole reply once its input exceeds `above` tokens."""

    above: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Pricing(Rates):
    long_context: LongContext | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Model:
    name: str
    """The provider's own name for it."""
    pricing: Pricing
    max_output_tokens: int
    """Per reply, reasoning included."""
    efforts: tuple[Effort, ...]
    """Accepted reasoning efforts."""
    default_effort: Effort
    """One of `efforts`, used when none is given."""
    compact_at: int
    """Tokens of context after which the conversation is shortened, unless the caller sets another number.
    This plus the longest reply must fit the context window."""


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


class CacheCounts(BaseModel, frozen=True, strict=True):
    """Missing or null counts mean zero."""

    cached_tokens: int | None = None
    cache_write_tokens: int | None = None


def tokens(inputs: int, outputs: int, cache: CacheCounts | None):
    return Tokens(
        inputs=inputs,
        outputs=outputs,
        cached=(cache and cache.cached_tokens) or 0,
        written=(cache and cache.cache_write_tokens) or 0,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Provider:
    name: ProviderName
    base_url: str
    """API base URL, the one `path` hangs off."""
    key_variable: str
    url_variable: str
    """Holds an API base URL. In Bench's environment it overrides `base_url`; in the harness it points at
    the proxy."""
    path: str
    """The one path under the API base URL that serves the models."""
    api: Api
    count_tokens: Callable[[object], Tokens]
    """Reads a reply's usage, as an SDK object or JSON. Raises ValueError when it holds no valid counts."""
    models: tuple[Model, ...]


def cost(pricing: Pricing, tokens: Tokens):
    """Billionths of a USD."""
    long = pricing.long_context
    rates = long if long and tokens.inputs > long.above else pricing
    fresh = tokens.inputs - tokens.cached - tokens.written
    return (
        rates.fresh * fresh
        + rates.cached * tokens.cached
        + rates.written * tokens.written
        + rates.output * tokens.outputs
    )


def in_usd(billionths: int):
    return billionths / 1_000_000_000
