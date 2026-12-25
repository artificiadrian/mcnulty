"""The providers' paths on the proxy, and the trusted settings with which it reaches them."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from urllib.parse import SplitResult, urlsplit

from mcnulty.providers.base import Provider

DRAIN_SECONDS = 5


def proxy_path(provider: Provider):
    """Path of the provider's API base URL on the proxy: the provider's name plus its real base path."""
    return f"/{provider.name}{urlsplit(provider.base_url).path}"


@dataclass(frozen=True, slots=True)
class Upstream:
    base: SplitResult
    key: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Route:
    """Where the proxy sends the requests of one of its paths."""

    provider: Provider
    upstream: Upstream | None
    """None when the provider's key is not set."""


def routes(providers: Iterable[Provider], environ: Mapping[str, str]):
    """Every provider's route by its full path on the proxy. Raises ValueError for unusable settings."""
    return {
        proxy_path(provider) + provider.path: Route(provider, read_upstream(provider, environ))
        for provider in providers
    }


def read_upstream(provider: Provider, environ: Mapping[str, str]):
    """None without a key in `environ`. Raises ValueError for a base URL whose path is not the provider's
    API base path, since the proxy appends API paths to it."""
    if not (key := environ.get(provider.key_variable)):
        return None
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
    return Upstream(parts, key)
