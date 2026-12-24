"""How to reach a provider, and the file through which a caller such as Bench hands that to McNulty."""

from collections.abc import Mapping

from pydantic import BaseModel

from mcnulty.providers.base import ProviderName

HARNESS_MODEL_PATH = "/run/mcnulty/model.json"
"""Read once at startup in place of environment variables, so the agent's own shell cannot read the proxy
address or token. McNulty deletes it after reading and falls back to the environment when the file is absent,
as in local or hand-started use."""


class Access(BaseModel, frozen=True, strict=True):
    base_url: str
    """The API base URL, the provider's own or a proxy's."""
    key: str
    """The provider's key, or the token a proxy accepts."""


class HarnessModel(BaseModel, frozen=True, strict=True):
    """The file's content, one entry per provider."""

    providers: Mapping[ProviderName, Access]
