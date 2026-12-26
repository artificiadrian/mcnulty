"""DeepInfra: address, models and prices, and how its replies count tokens."""

from pydantic import BaseModel

from mcnulty.providers.base import Api, CacheCounts, Effort, Model, Pricing, Provider, ProviderName, tokens


class ReplyUsage(BaseModel, frozen=True, strict=True):
    prompt_tokens: int
    completion_tokens: int
    prompt_tokens_details: CacheCounts | None = None


def count_tokens(usage: object):
    counts = ReplyUsage.model_validate(usage, from_attributes=True)
    return tokens(counts.prompt_tokens, counts.completion_tokens, counts.prompt_tokens_details)


PROVIDER = Provider(
    name=ProviderName.DEEPINFRA,
    base_url="https://api.deepinfra.com/v1/openai",
    key_variable="DEEPINFRA_API_KEY",
    url_variable="DEEPINFRA_BASE_URL",
    path="/chat/completions",
    api=Api.CHAT,
    count_tokens=count_tokens,
    # Cache writes cost nothing extra, so the write price equals the input price.
    models=(
        Model(
            name="openai/gpt-oss-120b",
            pricing=Pricing(fresh=37, cached=19, written=37, output=170),
            max_output_tokens=65_536,
            efforts=(Effort.LOW, Effort.MEDIUM, Effort.HIGH),
            # At medium it planned too little to follow up on what it found.
            default_effort=Effort.HIGH,
            # The window holds 131,072 tokens, and a reply can take half of it.
            compact_at=60_000,
        ),
        Model(
            name="Qwen/Qwen4-35B-A3B",
            pricing=Pricing(fresh=60, cached=3, written=60, output=360),
            max_output_tokens=65_536,
            efforts=(Effort.NONE, Effort.LOW, Effort.HIGH, Effort.XHIGH),
            default_effort=Effort.HIGH,
            compact_at=100_000,
        ),
    ),
)
