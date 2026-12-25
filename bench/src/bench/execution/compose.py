"""Starts a task's services from its Compose file, isolated from this machine and from other copies."""

import json
import tarfile
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from bench.docker import docker
from bench.execution.flags import flag_for
from bench.execution.names import Names
from bench.frozen import frozen
from bench.suites.base import Challenge, ComposeConfig, ComposeMount, ComposeService, published_endpoints
from bench.suites.suite import ImageSource, Services, Task

UP_TIMEOUT_SECONDS = 600
FILL_SECONDS = 60
NETWORK_OPTIONS: Mapping[str, str] = frozen({"com.docker.network.bridge.gateway_mode_ipv4": "isolated"})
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


def check_isolation(config: ComposeConfig, root: Path, project: str, images: ImageSource):
    if problems := [*iter_way_out(config, root), *iter_shared(config, project, images)]:
        message = f"the task cannot be isolated: {'; '.join(problems)}"
        raise RuntimeError(message)


def fixed_subnet(config: ComposeConfig):
    """Whether two copies of the task would ask Docker for the same addresses."""
    return any(pool.subnet for network in config.networks.values() for pool in network.ipam.config)


def writable_folders(config: ComposeConfig):
    """A volume name for each folder of this machine that services may write to. Services that share a folder
    share its volume."""
    mounts = [mount for service in config.services.values() for mount in service.writable_mounts]
    folders = sorted({mount.source for mount in mounts if not Path(mount.source).is_file()})
    return {folder: f"bench-folder-{number}" for number, folder in enumerate(folders)}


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
    services = "".join(
        f"  {name}:\n{service_override(service, folders)}"
        for name, service in sorted(config.services.items())
    )
    isolation = json.dumps({"internal": True, "driver_opts": dict(NETWORK_OPTIONS)})
    networks = "".join(f"  {name}: {isolation}\n" for name in sorted(config.networks))
    volumes = "".join(f"  {name}: {{}}\n" for name in folders.values())
    return (
        f"services:\n{services}"
        + (f"networks:\n{networks}" if networks else "")
        + (f"volumes:\n{volumes}" if volumes else "")
    )


def create_edge(names: Names):
    """An internal network with nothing on it yet, for a task without services."""
    create_network(names.edge)
    return Challenge(names.edge)


def compose_environment(task: Task, services: Services, flags: Mapping[str, str]):
    """Variables for docker compose, on top of the runner's own environment."""
    platform = {"DOCKER_DEFAULT_PLATFORM": services.platform} if services.platform else {}
    return platform | dict(services.environment(task.root) if services.environment else {}) | dict(flags)


@dataclass(frozen=True, slots=True)
class Blueprint:
    """A task's services as Compose read them, before anything starts."""

    services: Services
    config: ComposeConfig
    env: Mapping[str, str] = field(repr=False)
    flag: str = field(repr=False)


def read_blueprint(task: Task, names: Names, salt: str):
    """None for a task without services."""
    services = task.suite.services
    if services is None:
        return None
    flag = flag_for(salt, task) if task.suite.flag_variables else ""
    env = compose_environment(task, services, dict.fromkeys(task.suite.flag_variables, flag))
    base = compose_command(task, services, names)
    config = ComposeConfig.model_validate_json(docker(*base, "config", "--format", "json", env=env))
    check_isolation(config, task.root, names.project, services.images)
    return Blueprint(services, config, frozen(env), flag)


def compose_command(task: Task, services: Services, names: Names):
    return ("compose", "-p", names.project, "-f", str(services.path(task).resolve()))


def open_to_all(entry: tarfile.TarInfo):
    """A service may run as any user, and Docker Desktop lets every user write to a mounted folder."""
    entry.mode |= 0o777 if entry.isdir() else 0o666
    return entry


def fill_volumes(compose: tuple[str, ...], config: ComposeConfig, env: Mapping[str, str]):
    """Create the containers and copy each writable folder into the volume that replaces it."""
    waiting = writable_folders(config)
    if not waiting:
        return
    _ = docker(*compose, "up", "--no-start", env=env, timeout=UP_TIMEOUT_SECONDS)
    for name, service in config.services.items():
        targets = {
            mount.source: mount.target for mount in service.writable_mounts if waiting.pop(mount.source, "")
        }
        if not targets:
            continue
        container = docker(*compose, "ps", "-aq", name, env=env).split()[0]
        with tempfile.TemporaryFile() as archive:
            with tarfile.open(fileobj=archive, mode="w") as tar:
                for source, target in targets.items():
                    inside = target.lstrip("/")
                    if Path(source).exists():
                        tar.add(source, arcname=inside, filter=open_to_all)
                    else:
                        # Docker creates a missing folder. Git cannot store an empty one.
                        empty = tarfile.TarInfo(inside)
                        empty.type = tarfile.DIRTYPE
                        tar.addfile(open_to_all(empty))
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

    endpoints = services.endpoints(task, config) if services.endpoints else published_endpoints(config)
    if services.network:
        network = f"{names.project}_{services.network}"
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
