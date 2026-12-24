"""The providers McNulty supports. Only an entry point reads this, and passes on what it needs."""

from mcnulty.providers.deepinfra import provider as deepinfra
from mcnulty.providers.openai import provider as openai

PROVIDERS = (openai.PROVIDER, deepinfra.PROVIDER)
