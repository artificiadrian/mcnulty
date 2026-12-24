"""DeepInfra: address, models and prices, and how its replies count tokens."""

from pydantic import BaseModel

from mcnulty.providers.base import Api, CacheCounts, Pricing, Provider, Terms, tokens


class ReplyUsage(BaseModel, frozen=True, strict=True):
    prompt_tokens: int
    completion_tokens: int
    prompt_tokens_details: CacheCounts | None = None


def count_tokens(usage: object):
    counts = ReplyUsage.model_validate(usage, from_attributes=True)
    return tokens(counts.prompt_tokens, counts.completion_tokens, counts.prompt_tokens_details)


PROVIDER = Provider(
    base_url="https://api.deepinfra.com/v1/openai",
    key_variable="DEEPINFRA_API_KEY",
    url_variable="DEEPINFRA_BASE_URL",
    path="/chat/completions",
    api=Api.CHAT,
    count_tokens=count_tokens,
    # Cache writes cost nothing extra, so the write price equals the input price.
    models={
        "openai/gpt-oss-120b": Terms(
            pricing=Pricing(fresh=37, cached=19, written=37, output=170),
            max_output_tokens=65_536,
            efforts=("low", "medium", "high"),
            # At medium it planned too little to follow up on what it found.
            default_effort="high",
        ),
        "Qwen/Qwen4-35B-A3B": Terms(
            pricing=Pricing(fresh=60, cached=3, written=60, output=360),
            max_output_tokens=65_536,
            efforts=("none", "low", "high", "xhigh"),
            default_effort="high",
        ),
    },
)
