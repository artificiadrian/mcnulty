"""The file through which a caller such as Bench hands McNulty its model access."""

from collections.abc import Mapping

from pydantic import BaseModel

from mcnulty.providers.registry import ProviderName

HARNESS_MODEL_PATH = "/run/mcnulty/model.json"
"""Read once at startup in place of environment variables, so the agent's own shell cannot read the proxy
address or token. McNulty deletes it after reading and falls back to the environment when the file is absent,
as in local or hand-started use."""


class ProxyAccess(BaseModel, frozen=True, strict=True):
    """How the harness reaches one provider through the caller's proxy."""

    base_url: str
    """The provider's API base URL on the proxy, with the provider's own base path."""
    key: str
    """The run token the proxy accepts, not a real provider key."""


class HarnessModel(BaseModel, frozen=True, strict=True):
    """The file's content, one entry per provider."""

    providers: Mapping[ProviderName, ProxyAccess]
