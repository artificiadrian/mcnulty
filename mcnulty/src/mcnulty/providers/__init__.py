"""Provider registry and model ids of the form `<provider>/<model>`."""

import catalog
from catalog import ProviderName, model_ids
from pydantic import BaseModel, model_validator

from mcnulty.model import Provider
from mcnulty.providers import groq, openai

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


class Model(BaseModel, frozen=True, strict=True):
    id: str = DEFAULT_ID
    """Split at the first slash. The model part may contain slashes."""
    effort: str = "high"
    """The default model's default effort. Tested."""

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
    def provider_name(self):
        return ProviderName(self.id.partition("/")[0])

    @property
    def provider(self):
        return PROVIDERS[self.provider_name]

    @property
    def key_variable(self):
        return catalog.PROVIDERS[self.provider_name].key_variable

    @property
    def pricing(self):
        return catalog.PROVIDERS[self.provider_name].models[self.name]

    @property
    def name(self):
        """Provider's model name."""
        return self.id.partition("/")[2]

    @property
    def terms(self):
        return self.provider.models[self.name]
