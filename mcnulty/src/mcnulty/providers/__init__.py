"""The providers McNulty can call, and the model ids that name them: `<provider>/<model>`."""

from enum import StrEnum

from openai.types.shared import ReasoningEffort
from pydantic import BaseModel, field_validator

from mcnulty.model import Provider
from mcnulty.providers import groq, openai


class ProviderName(StrEnum):
    OPENAI = "openai"
    GROQ = "groq"


PROVIDERS: dict[ProviderName, Provider] = {
    ProviderName.OPENAI: openai.PROVIDER,
    ProviderName.GROQ: groq.PROVIDER,
}


def model_ids():
    return [f"{name}/{model}" for name, provider in PROVIDERS.items() for model in provider.models]


class Model(BaseModel, frozen=True, strict=True):
    id: str = "openai/gpt-6-luna"
    """The provider, a slash and the provider's name for the model, which may hold slashes itself."""
    effort: ReasoningEffort = "medium"

    @field_validator("id")
    @classmethod
    def check_id(cls, value: str):
        if value not in model_ids():
            message = f"unknown model {value!r}, expected one of {', '.join(model_ids())}"
            raise ValueError(message)
        return value

    @property
    def provider_name(self):
        return ProviderName(self.id.partition("/")[0])

    @property
    def provider(self):
        return PROVIDERS[self.provider_name]

    @property
    def name(self):
        """The provider's name for the model."""
        return self.id.partition("/")[2]

    @property
    def terms(self):
        return self.provider.models[self.name]
