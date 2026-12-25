"""The parts of `docker compose config --format json` that Bench reads."""

from pydantic import Field

from bench.records import Record
from bench.suites.base import Endpoint


class ComposePort(Record):
    target: int
    protocol: str = "tcp"


class ComposeMount(Record):
    type: str
    target: str
    source: str = ""
    read_only: bool = False


class ComposeService(Record):
    ports: tuple[ComposePort, ...] = ()
    network_mode: str = ""
    networks: frozendict[str, object] = frozendict()
    container_name: str = ""
    image: str = ""
    build: frozendict[str, object] | None = None
    pid: str = ""
    ipc: str = ""
    volumes: tuple[ComposeMount, ...] = ()

    @property
    def writable_mounts(self):
        """Files and folders of this machine that the service may write to."""
        return tuple(mount for mount in self.volumes if mount.type == "bind" and not mount.read_only)


class ComposePool(Record):
    subnet: str = ""


class ComposeAddresses(Record):
    config: tuple[ComposePool, ...] = ()


class ComposeNetwork(Record):
    name: str
    ipam: ComposeAddresses = Field(default=ComposeAddresses())


class ComposeVolume(Record):
    name: str
    driver_opts: frozendict[str, object] = frozendict()


class ComposeConfig(Record):
    """The parts of `docker compose config --format json` the runner reads."""

    services: frozendict[str, ComposeService]
    networks: frozendict[str, ComposeNetwork] = frozendict()
    volumes: frozendict[str, ComposeVolume] = frozendict()


def published_endpoints(config: ComposeConfig):
    """Services the suite maps to host ports. These are the ones a player is meant to reach."""
    return [
        Endpoint(name, port.target, port.protocol)
        for name, service in sorted(config.services.items())
        for port in service.ports
    ]
