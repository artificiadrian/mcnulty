"""Opens a provider's client. Each SDK is an optional extra, so a client is imported only when it is used."""

from mcnulty.providers.access import Access
from mcnulty.providers.base import Provider, ProviderName


def connect(provider: Provider, access: Access):
    match provider.name:
        case ProviderName.OPENAI:
            from mcnulty.providers.openai import client

            return client.connect(access.base_url, access.key)
        case ProviderName.DEEPINFRA:
            from mcnulty.providers.deepinfra import client

            return client.connect(access.base_url, access.key)
