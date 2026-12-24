"""Every provider's client by name. Apart from the registry, so reading a price loads no SDK."""

from collections.abc import Callable
from contextlib import AbstractContextManager

from mcnulty.model import Respond
from mcnulty.providers.deepinfra import client as deepinfra
from mcnulty.providers.openai import client as openai
from mcnulty.providers.registry import ProviderName

type Connect = Callable[[str, str], AbstractContextManager[Respond]]
"""Opens an SDK client for the given API base URL and key."""

CLIENTS: dict[ProviderName, Connect] = {
    ProviderName.OPENAI: openai.connect,
    ProviderName.DEEPINFRA: deepinfra.connect,
}
