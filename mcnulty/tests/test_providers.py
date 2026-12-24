from pathlib import Path

import pytest

import mcnulty
from mcnulty.providers.base import Tokens, cost
from mcnulty.providers.deepinfra.provider import PROVIDER as DEEPINFRA
from mcnulty.providers.openai.provider import PROVIDER as OPENAI

[LUNA] = OPENAI.models
GPT_OSS, _ = DEEPINFRA.models
USAGE = {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10},
         "output_tokens": 10}  # fmt: skip


def test_cache_counts_are_priced_apart():
    assert cost(LUNA.pricing, OPENAI.count_tokens(USAGE)) == 70 * 100 + 20 * 10 + 10 * 125 + 10 * 500


def test_long_context_rates():
    usage = USAGE | {"input_tokens": 272_000}
    assert cost(LUNA.pricing, OPENAI.count_tokens(usage)) == 271_970 * 100 + 1450 + 10 * 500
    usage = USAGE | {"input_tokens": 272_001}
    assert cost(LUNA.pricing, OPENAI.count_tokens(usage)) == (271_971 * 100 + 1450) * 2 + 10 * 750


def test_chat_usage_without_cache_counts():
    """Chat hosts may leave out cache counts or send null, and have no long-context rates."""
    usage = {"prompt_tokens": 300_000, "prompt_tokens_details": None, "completion_tokens": 10}
    assert cost(GPT_OSS.pricing, DEEPINFRA.count_tokens(usage)) == 300_000 * 37 + 10 * 170
    null = usage | {"prompt_tokens_details": {"cached_tokens": None}}
    assert DEEPINFRA.count_tokens(null) == DEEPINFRA.count_tokens(usage)


@pytest.mark.parametrize(
    "usage",
    [
        {"prompt_tokens": 10.5, "completion_tokens": 1},
        {"prompt_tokens": "10", "completion_tokens": 1},
        {"prompt_tokens": True, "completion_tokens": 1},
        {"prompt_tokens": -1, "completion_tokens": 1},
        {"prompt_tokens": 10, "completion_tokens": 1, "prompt_tokens_details": {"cached_tokens": 11}},
        {"completion_tokens": 1},
    ],
)
def test_token_counts_must_be_counts(usage: dict[str, object]):
    with pytest.raises(ValueError):  # noqa: PT011 - pydantic's message varies by field.
        _ = DEEPINFRA.count_tokens(usage)


@pytest.mark.parametrize("cached", [-1, 0.5, True, "1", 10])
def test_stored_counts_enforce_the_same_limits(cached: object):
    with pytest.raises(ValueError):  # noqa: PT011 - different type and range errors.
        _ = Tokens.model_validate({"inputs": 10, "outputs": 2, "cached": cached, "written": 1})


def test_only_the_entry_point_reads_the_registry():
    """Everything below `main` gets the provider and model it works with as arguments."""
    package = Path(mcnulty.__file__).parent
    readers = {path.name for path in package.rglob("*.py") if "providers.registry" in path.read_text("utf-8")}
    assert readers == {"cli.py"}
