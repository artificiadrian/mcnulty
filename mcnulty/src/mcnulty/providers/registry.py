"""Every provider by name."""

from enum import StrEnum

from mcnulty.providers.deepinfra import provider as deepinfra
from mcnulty.providers.openai import provider as openai


class ProviderName(StrEnum):
    OPENAI = "openai"
    DEEPINFRA = "deepinfra"


PROVIDERS = {
    ProviderName.OPENAI: openai.PROVIDER,
    ProviderName.DEEPINFRA: deepinfra.PROVIDER,
}


def model_ids():
    """`<provider>/<model>`. The model part may contain slashes."""
    return [f"{name}/{model}" for name, provider in PROVIDERS.items() for model in provider.models]
