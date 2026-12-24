"""Translate provider routes and trusted provider settings for the proxy and harness."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from urllib.parse import SplitResult, urlsplit

from mcnulty.providers.access import Access, HarnessModel
from mcnulty.providers.base import Provider

MANUAL_PORT = 8000
"""The port for a hand-started machine. An automated run picks a random one."""
DRAIN_SECONDS = 5


def proxy_path(provider: Provider):
    """Path of the provider's API base URL on the proxy: the provider's name plus its real base path."""
    return f"/{provider.name}{urlsplit(provider.base_url).path}"


def harness_model(providers: Iterable[Provider], base_url: str, token: str):
    """The harness's model access through the proxy at `base_url`: one entry per provider."""
    return HarnessModel(
        providers={
            provider.name: Access(base_url=base_url + proxy_path(provider), key=token)
            for provider in providers
        }
    )


def harness_variables(providers: Iterable[Provider], base_url: str, token: str):
    """Environment that points each provider's SDK at the proxy at `base_url`. Used for a hand-started
    machine; an automated run delivers `harness_model` as a file instead."""
    variables: dict[str, str] = {}
    for provider in providers:
        variables[provider.url_variable] = base_url + proxy_path(provider)
        variables[provider.key_variable] = token
    return variables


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
