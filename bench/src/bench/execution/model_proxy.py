"""The proxy that gives a harness its models, and the harness's access to it."""

import secrets
from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass, field
from time import monotonic, sleep

from mcnulty.providers.base import Provider

from bench.docker import DockerError, DockerTimeout, docker
from bench.proxy import config as proxy
from bench.records import frozen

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


def hidden_access():
    """A random port, so a scan of common ports misses the proxy."""
    return ProxyAccess(secrets.choice(PROXY_PORTS))


def harness_model(providers: Iterable[Provider], access: ProxyAccess):
    """The harness's model access, delivered as a file so it stays out of the environment."""
    return proxy.harness_model(providers, access.url, access.token)


def create_proxy(
    name: str,
    cents: int,
    access: ProxyAccess,
    settings: Mapping[str, str],
    *,
    image: str,
    label: str | None = None,
):
    return docker(
        "create", "--name", name, "--init", "--memory", "2g",
        "--add-host", "host.docker.internal:host-gateway",
        *(("--label", label) if label else ()),
        # `-e NAME` copies the variable from docker's environment, which keeps keys off the command line.
        *(arg for variable in settings for arg in ("-e", variable)),
        "-e", f"PROXY_TOKEN={access.token}",
        "-e", f"PROXY_PORT={access.port}",
        "-e", f"CENTS={cents}", image, env=settings,
    ).strip()  # fmt: skip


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
