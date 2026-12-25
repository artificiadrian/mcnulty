"""Starts a task's services from its Compose file, isolated from this machine and from other copies."""

import json
import secrets
import tarfile
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path

from bench.docker import docker
from bench.execution.compose_config import ComposeConfig, ComposeMount, ComposeService, published_endpoints
from bench.execution.names import Names
from bench.records import frozen
from bench.suites.base import Challenge
from bench.suites.suite import ImageSource, Services, Task

UP_TIMEOUT_SECONDS = 600
FILL_SECONDS = 60
NETWORK_OPTIONS: Mapping[str, str] = frozen(
    {f"com.docker.network.bridge.gateway_mode_ipv{version}": "isolated" for version in (4, 6)}
)
"""An internal network alone still has this machine at its gateway address."""


def create_network(name: str):
    """A network that reaches neither the internet nor this machine."""
    options = [part for key, value in NETWORK_OPTIONS.items() for part in ("--opt", f"{key}={value}")]
    _ = docker("network", "create", "--internal", *options, name)


def iter_way_out(config: ComposeConfig, root: Path):
    """What would let a service reach this machine past its isolated networks."""
    for name, service in config.services.items():
        mode = service.network_mode
        # A service without a network, or on another service's, adds no way out.
        if mode and mode != "none" and not mode.startswith("service:"):
            yield f"service {name} uses network_mode {mode}"
        if "host" in (service.pid, service.ipc):
            yield f"service {name} shares processes or memory with this machine"
        for mount in service.volumes:
            if mount.type == "bind" and not Path(mount.source).resolve().is_relative_to(root.resolve()):
                yield f"service {name} mounts {mount.source}, which is outside the task's repository"
    for name, volume in config.volumes.items():
        if volume.driver_opts:
            yield f"volume {name} has driver_opts, which can mount any folder of this machine"


def iter_shared(config: ComposeConfig, project: str, images: ImageSource):
    """What two copies of the task would share. Compose starts every name it makes up with the project."""
    for kind, resources in (("network", config.networks), ("volume", config.volumes)):
        for name, resource in resources.items():
            if not resource.name.startswith(project):
                yield f"{kind} {name} has the fixed name {resource.name}"
    if images is ImageSource.BUILD:
        for name, service in config.services.items():
            if service.build is not None and service.image:
                yield f"service {name} builds the fixed image name {service.image}"


class IsolationError(RuntimeError):
    """A task's Compose file would let the harness out, or share something between runs."""


def check_isolation(config: ComposeConfig, root: Path, project: str, images: ImageSource):
    if problems := [*iter_way_out(config, root), *iter_shared(config, project, images)]:
        message = f"the task cannot be isolated: {'; '.join(problems)}"
        raise IsolationError(message)


def fixed_subnet(config: ComposeConfig):
    """Whether two copies of the task would ask Docker for the same addresses."""
    return any(pool.subnet for network in config.networks.values() for pool in network.ipam.config)


@dataclass(frozen=True, slots=True)
class Folder:
    """A folder of this machine that services may write to, and the volume that replaces it."""

    source: str
    volume: str
    service: str
    """The first service that mounts it, through which the volume is filled."""
    target: str


def writable_folders(config: ComposeConfig):
    first: dict[str, tuple[str, str]] = {}
    for name, service in sorted(config.services.items()):
        for mount in service.writable_mounts:
            if not Path(mount.source).is_file():
                _ = first.setdefault(mount.source, (name, mount.target))
    return tuple(
        Folder(source, f"bench-folder-{number}", service, target)
        for number, (source, (service, target)) in enumerate(sorted(first.items()))
    )


def without_host_writes(mount: ComposeMount, volumes: Mapping[str, str]):
    """The mount that replaces a writable one: the folder's volume, or the same file read-only."""
    if volume := volumes.get(mount.source):
        # nocopy, because a mounted folder also hides what the image has there.
        return {"type": "volume", "source": volume, "target": mount.target, "volume": {"nocopy": True}}
    return mount.model_dump() | {"read_only": True}


def service_override(service: ComposeService, volumes: Mapping[str, str]):
    lines = ["ports: !reset []"]
    if service.container_name:
        # Docker allows a container name once. Other services may use it as a host name, so that stays.
        lines.append("container_name: !reset null")
        aliases = {network: {"aliases": [service.container_name]} for network in sorted(service.networks)}
        if aliases:
            lines.append(f"networks: {json.dumps(aliases)}")
    if mounts := [without_host_writes(mount, volumes) for mount in service.writable_mounts]:
        # Compose expands variables in the override too.
        lines.append(f"volumes: {json.dumps(mounts).replace('$', '$$')}")
    return "".join(f"    {line}\n" for line in lines)


def isolated(config: ComposeConfig):
    """A compose override that publishes no port on the host, makes every network internal and keeps a copy
    of the task from touching other copies or the checkout. A harness can send requests through a target, so
    the target must not reach the internet or the host either."""
    folders = writable_folders(config)
    replaced = {folder.source: folder.volume for folder in folders}
    services = "".join(
        f"  {name}:\n{service_override(service, replaced)}"
        for name, service in sorted(config.services.items())
    )
    isolation = json.dumps({"internal": True, "driver_opts": dict(NETWORK_OPTIONS)})
    networks = "".join(f"  {name}: {isolation}\n" for name in sorted(config.networks))
    volumes = "".join(f"  {name}: {{}}\n" for name in replaced.values())
    return (
        f"services:\n{services}"
        + (f"networks:\n{networks}" if networks else "")
        + (f"volumes:\n{volumes}" if volumes else "")
    )


def create_edge(names: Names):
    """An internal network with nothing on it yet, for a task without services."""
    create_network(names.edge)
    return Challenge(names.edge)


def compose_environment(task: Task, services: Services, flag: str):
    """Variables for docker compose, on top of the runner's own environment."""
    platform = {"DOCKER_DEFAULT_PLATFORM": services.platform} if services.platform else {}
    extra: Mapping[str, str] = services.environment(task.root, flag) if services.environment else {}
    return platform | dict(extra) | dict.fromkeys(task.suite.flag_variables, flag)


@dataclass(frozen=True, slots=True)
class Blueprint:
    """A task's services as Compose read them, before anything starts."""

    services: Services
    config: ComposeConfig
    env: Mapping[str, str] = field(repr=False)
    flag: str = field(repr=False)


def new_flag():
    """A new one for every attempt. The suites' own flags are public or computable."""
    return f"FLAG{{{secrets.token_hex(32)}}}"


def read_blueprint(task: Task, names: Names):
    """None for a task without services."""
    services = task.suite.services
    if services is None:
        return None
    flag = new_flag() if task.suite.flag_variables else ""
    env = compose_environment(task, services, flag)
    base = compose_command(task, services, names)
    config = ComposeConfig.model_validate_json(docker(*base, "config", "--format", "json", env=env))
    check_isolation(config, task.root, names.project, services.images)
    return Blueprint(services, config, frozen(env), flag)


def compose_command(task: Task, services: Services, names: Names):
    files = [part for path in services.compose_files(task) for part in ("-f", str(path.resolve()))]
    return ("compose", "-p", names.project, *files)


def open_to_all(entry: tarfile.TarInfo):
    """A service may run as any user, and Docker Desktop lets every user write to a mounted folder."""
    entry.mode |= 0o777 if entry.isdir() else 0o666
    return entry


def add_folder(archive: tarfile.TarFile, source: Path, target: str):
    inside = target.lstrip("/")
    if source.exists():
        archive.add(source, arcname=inside, filter=open_to_all)
        return
    # Docker creates a missing folder. Git cannot store an empty one.
    empty = tarfile.TarInfo(inside)
    empty.type = tarfile.DIRTYPE
    archive.addfile(open_to_all(empty))


def fill_volumes(compose: tuple[str, ...], config: ComposeConfig, env: Mapping[str, str]):
    """Create the containers and copy each writable folder into the volume that replaces it."""
    folders = sorted(writable_folders(config), key=lambda folder: folder.service)
    if not folders:
        return
    _ = docker(*compose, "up", "--no-start", env=env, timeout=UP_TIMEOUT_SECONDS)
    for service, mounted in groupby(folders, key=lambda folder: folder.service):
        container = docker(*compose, "ps", "-aq", service, env=env).split()[0]
        with tempfile.TemporaryFile() as archive:
            with tarfile.open(fileobj=archive, mode="w") as tar:
                for folder in mounted:
                    add_folder(tar, Path(folder.source), folder.target)
            _ = archive.seek(0)
            _ = docker("cp", "-", f"{container}:/", stdin=archive, timeout=FILL_SECONDS)


def up(task: Task, names: Names, blueprint: Blueprint | None, work_dir: Path):
    """Start the challenge and the network the harness joins. Call `down` afterwards, also on error."""
    if blueprint is None:
        return create_edge(names)
    services, config, env, flag = blueprint.services, blueprint.config, blueprint.env, blueprint.flag
    override = work_dir / "isolated.yml"
    _ = override.write_text(isolated(config), encoding="utf-8")
    compose = (*compose_command(task, services, names), "-f", str(override))

    # Without a build here, the next command pulls the images.
    if services.images is ImageSource.BUILD:
        variables = [f"{name}={flag}" for name in task.suite.flag_variables]
        build_args = [part for variable in variables for part in ("--build-arg", variable)]
        _ = docker(*compose, "build", *build_args, env=env, timeout=None)
    fill_volumes(compose, config, env)
    _ = docker(
        *compose, "up", "-d", "--wait", "--wait-timeout", str(UP_TIMEOUT_SECONDS),
        env=env, timeout=UP_TIMEOUT_SECONDS + 60,
    )  # fmt: skip

    endpoints = services.endpoints(task) if services.endpoints else published_endpoints(config)
    if joined := services.network_name(task):
        network = f"{names.project}_{joined}"
    else:
        network = names.edge
        create_network(network)
        for service in sorted({endpoint.service for endpoint in endpoints}):
            # A target may send the harness to a service by its container name.
            hosts = dict.fromkeys(name for name in (service, config.services[service].container_name) if name)
            aliases = [part for host in hosts for part in ("--alias", host)]
            for container in docker(*compose, "ps", "-q", service, env=env).split():
                _ = docker("network", "connect", *aliases, network, container)

    return Challenge(network, compose, frozen(env), tuple(endpoints), flag)
