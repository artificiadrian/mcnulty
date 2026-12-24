"""Translate provider routes and trusted provider settings for the proxy and harness."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import SplitResult, urlsplit

from mcnulty.providers.access import HarnessModel, ProxyAccess
from mcnulty.providers.registry import PROVIDERS, ProviderName

MANUAL_PORT = 8000
"""The port for a hand-started machine. An automated run picks a random one."""
DRAIN_SECONDS = 5


def proxy_path(name: ProviderName):
    """Path of the provider's API base URL on the proxy: the provider's name plus its real base path."""
    return f"/{name}{urlsplit(PROVIDERS[name].base_url).path}"


@dataclass(frozen=True, slots=True)
class Route:
    provider: ProviderName
    path: str
    """Path under the provider's API base URL."""

    @property
    def api(self):
        return PROVIDERS[self.provider].api


ROUTES = {
    proxy_path(name) + provider.path: Route(name, provider.path) for name, provider in PROVIDERS.items()
}


def harness_model(base_url: str, token: str):
    """The harness's model access through the proxy at `base_url`: one entry per provider."""
    return HarnessModel(
        providers={name: ProxyAccess(base_url=base_url + proxy_path(name), key=token) for name in PROVIDERS}
    )


def harness_variables(base_url: str, token: str):
    """Environment that points each provider's SDK at the proxy at `base_url`. Used for a hand-started
    machine; an automated run delivers `harness_model` as a file instead."""
    model = harness_model(base_url, token)
    variables: dict[str, str] = {}
    for name, provider in PROVIDERS.items():
        variables[provider.url_variable] = model.providers[name].base_url
        variables[provider.key_variable] = model.providers[name].key
    return variables


@dataclass(frozen=True, slots=True)
class Upstream:
    base: SplitResult
    key: str = field(repr=False)


def upstreams(environ: Mapping[str, str]):
    """Providers whose key is in `environ`. Raises ValueError for a base URL whose path is not the
    provider's API base path, since the proxy appends API paths to it."""
    found: dict[ProviderName, Upstream] = {}
    for name, provider in PROVIDERS.items():
        if not (key := environ.get(provider.key_variable)):
            continue
        base_url = environ.get(provider.url_variable, provider.base_url).rstrip("/")
        path = urlsplit(provider.base_url).path
        message = (
            f"{provider.url_variable} must be an http(s) API base URL ending in {path}. "
            "Use HTTPS outside localhost, loopback and host.docker.internal."
        )
        try:
            parts = urlsplit(base_url)
            port = parts.port
        except ValueError:
            raise ValueError(message) from None
        local = parts.hostname in {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
        if (
            not parts.hostname
            or parts.username is not None
            or port == 0
            or parts.netloc.endswith(":")
            or not base_url.isascii()
            or not base_url.isprintable()
            or any(c in base_url for c in " ?#\\")
            or not parts.path.endswith(path)
            or not (parts.scheme == "https" or (parts.scheme == "http" and local))
        ):
            raise ValueError(message)
        if not key.isascii() or not key.isprintable():
            message = f"invalid {provider.key_variable}"
            raise ValueError(message)
        found[name] = Upstream(parts, key)
    return found
