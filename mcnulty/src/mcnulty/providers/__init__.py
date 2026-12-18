"""Provider registry and model ids of the form `<provider>/<model>`."""

from enum import StrEnum

from pydantic import BaseModel, model_validator

from mcnulty.model import Provider
from mcnulty.providers import groq, openai


class ProviderName(StrEnum):
    OPENAI = "openai"
    GROQ = "groq"


PROVIDERS: dict[ProviderName, Provider] = {
    ProviderName.OPENAI: openai.PROVIDER,
    ProviderName.GROQ: groq.PROVIDER,
}


DEFAULT_ID = "openai/gpt-6-luna"


def default_effort(model_id: str):
    """None for an unknown model, which Model then rejects."""
    provider, _, name = model_id.partition("/")
    if provider not in ProviderName or name not in PROVIDERS[ProviderName(provider)].models:
        return None
    return PROVIDERS[ProviderName(provider)].models[name].default_effort


def model_ids():
    return [f"{name}/{model}" for name, provider in PROVIDERS.items() for model in provider.models]


class Model(BaseModel, frozen=True, strict=True):
    id: str = DEFAULT_ID
    """Split at the first slash. The model part may contain slashes."""
    effort: str = "medium"
    """The default model's default effort."""

    @model_validator(mode="after")
    def check(self):
        if self.id not in model_ids():
            message = f"unknown model {self.id!r}, expected one of {', '.join(model_ids())}"
            raise ValueError(message)
        if self.effort not in self.terms.efforts:
            message = f"{self.id} accepts effort {', '.join(self.terms.efforts)}"
            raise ValueError(message)
        return self

    @property
    def provider(self):
        return PROVIDERS[ProviderName(self.id.partition("/")[0])]

    @property
    def name(self):
        """Provider's model name."""
        return self.id.partition("/")[2]

    @property
    def terms(self):
        return self.provider.models[self.name]
