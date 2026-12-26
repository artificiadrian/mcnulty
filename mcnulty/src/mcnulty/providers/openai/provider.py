"""OpenAI: address, models and prices, and how its replies count tokens."""

from pydantic import BaseModel

from mcnulty.providers.base import (
    Api,
    CacheCounts,
    Effort,
    LongContext,
    Model,
    Pricing,
    Provider,
    ProviderName,
    tokens,
)


class ReplyUsage(BaseModel, frozen=True, strict=True):
    input_tokens: int
    output_tokens: int
    input_tokens_details: CacheCounts | None = None


def count_tokens(usage: object):
    counts = ReplyUsage.model_validate(usage, from_attributes=True)
    return tokens(counts.input_tokens, counts.output_tokens, counts.input_tokens_details)


PROVIDER = Provider(
    name=ProviderName.OPENAI,
    base_url="https://api.openai.com/v1",
    key_variable="OPENAI_API_KEY",
    url_variable="OPENAI_BASE_URL",
    path="/responses",
    api=Api.RESPONSES,
    count_tokens=count_tokens,
    models=(
        Model(
            name="gpt-6-luna",
            # Cache writes at the default 30-minute retention. McNulty does not ask for longer.
            pricing=Pricing(
                fresh=100,
                cached=10,
                written=125,
                output=500,
                # Input costs 2x and output 1.5x.
                long_context=LongContext(above=272_000, fresh=200, cached=20, written=250, output=750),
            ),
            max_output_tokens=128_000,
            efforts=tuple(Effort),
            # At medium it reasoned little before each call and guessed instead of testing.
            default_effort=Effort.HIGH,
            compact_at=100_000,
        ),
    ),
)
