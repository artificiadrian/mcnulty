"""The proxy that gives a harness its models, and the harness's access to it."""

import secrets
from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass, field
from time import monotonic, sleep

from mcnulty.providers.access import Access, HarnessModel
from mcnulty.providers.base import Provider

from bench.docker import DockerError, DockerTimeout, docker
from bench.proxy.config import DRAIN_SECONDS, proxy_path
from bench.records import frozen
from bench.settings import LOG_OPTIONS

PROXY_HOST = "model-proxy"
PROXY_READY_SECONDS = 30
# Above the usual service ports, and below the range Linux uses for outgoing connections.
PROXY_PORTS = range(10_000, 32_768)


@dataclass(frozen=True, slots=True)
class ModelSource:
    """The providers Bench offers, and the settings with which its proxy reaches them."""

    providers: tuple[Provider, ...]
    settings: frozendict[str, str] = field(repr=False)
    """Keys and base URLs by variable. Only the proxy's container receives them."""


def take_model_source(providers: tuple[Provider, ...], environ: MutableMapping[str, str]):
    """Move the providers' settings out of `environ`, so no program Bench starts can inherit a key."""
    names = [name for provider in providers for name in (provider.key_variable, provider.url_variable)]
    return ModelSource(providers, frozen({name: environ.pop(name) for name in names if name in environ}))


@dataclass(frozen=True, slots=True)
class ProxyAccess:
    """Where one proxy listens and the token it accepts."""

    port: int
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)

    @property
    def url(self):
        return f"http://{PROXY_HOST}:{self.port}"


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


def hidden_access():
    """A random port, so a scan of common ports misses the proxy."""
    return ProxyAccess(secrets.choice(PROXY_PORTS))


def create_proxy(name: str, cents: int, access: ProxyAccess, settings: Mapping[str, str], *, image: str):
    _ = docker(
        "create", "--name", name, "--init", *LOG_OPTIONS, "--memory", "2g",
        "--add-host", "host.docker.internal:host-gateway",
        # `-e NAME` copies the variable from docker's environment, which keeps keys off the command line.
        *(arg for variable in settings for arg in ("-e", variable)),
        "-e", f"PROXY_TOKEN={access.token}",
        "-e", f"PROXY_PORT={access.port}",
        "-e", f"CENTS={cents}", image, env=settings,
    )  # fmt: skip


def stop_proxy(name: str):
    """Let the proxy finish or give up its open calls, so its log holds every reply."""
    grace = DRAIN_SECONDS + 2
    _ = docker("stop", "--timeout", str(grace), name, timeout=grace + 5)


def start_proxy(name: str, network: str, port: int):
    deadline = monotonic() + PROXY_READY_SECONDS
    message = "the model proxy did not start"

    def remaining():
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise DockerTimeout(message)
        return seconds

    _ = docker("network", "connect", "--alias", PROXY_HOST, network, name, timeout=remaining())
    _ = docker("start", name, timeout=remaining())
    probe = f"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=1)"
    while True:
        try:
            _ = docker("exec", name, "python", "-c", probe, timeout=remaining())
        except DockerTimeout:
            raise DockerTimeout(message) from None
        except DockerError:
            sleep(min(0.2, remaining()))
        else:
            return
