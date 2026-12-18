"""Provider registry and model ids of the form `<provider>/<model>`."""

import catalog
from catalog import Pricing, ProviderName, model_ids
from pydantic import BaseModel

from mcnulty.model import Provider, Terms
from mcnulty.providers import groq, openai

PROVIDERS: dict[ProviderName, Provider] = {
    ProviderName.OPENAI: openai.PROVIDER,
    ProviderName.GROQ: groq.PROVIDER,
}


DEFAULT_ID = "openai/gpt-6-luna"


class Model(BaseModel, frozen=True, strict=True):
    """The provider, prices and limits selected together at input."""

    id: str
    name: str
    provider: Provider
    key_variable: str
    pricing: Pricing
    terms: Terms
    effort: str


def resolve(model_id: str = DEFAULT_ID, effort: str | None = None):
    """Split at the first slash because the provider's model name can contain slashes."""
    prefix, _, name = model_id.partition("/")
    try:
        key = ProviderName(prefix)
        provider = PROVIDERS[key]
        terms = provider.models[name]
    except ValueError, KeyError:
        message = f"unknown model {model_id!r}, expected one of {', '.join(model_ids())}"
        raise ValueError(message) from None
    source = catalog.PROVIDERS[key]
    if effort is None:
        effort = terms.default_effort
    if effort not in terms.efforts:
        message = f"{model_id} accepts effort {', '.join(terms.efforts)}"
        raise ValueError(message)
    return Model(
        id=model_id, name=name, provider=provider, key_variable=source.key_variable,
        pricing=source.models[name], terms=terms, effort=effort,
    )  # fmt: skip
