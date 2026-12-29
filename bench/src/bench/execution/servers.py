"""Starts Bench's own servers for a harness, on the network that only the harness shares."""

from time import monotonic, sleep

from bench.docker import DockerError, DockerTimeout, docker

READY_SECONDS = 30


def start_server(name: str, network: str, host: str, port: int, *others: str):
    """Start the created container `name`, which the harness reaches as `host` and by any `others`, and wait
    for its port."""
    deadline = monotonic() + READY_SECONDS
    message = f"{host} did not start"

    def remaining():
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise DockerTimeout(message)
        return seconds

    aliases = [part for alias in (host, *others) for part in ("--alias", alias)]
    _ = docker("network", "connect", *aliases, network, name, timeout=remaining())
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
