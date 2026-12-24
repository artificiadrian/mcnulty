import hashlib
import json
import logging
import re
import secrets
import subprocess
import tempfile
from collections.abc import Iterable, Mapping, MutableMapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, sleep

from mcnulty.providers.base import Provider

from bench import paths
from bench.docker import DockerError, DockerTimeout, docker, run_docker
from bench.frozen import frozen
from bench.locks import BusyError, batch_lock, exclusive, is_locked, lock_path
from bench.proxy import config as proxy
from bench.suites.base import Challenge, ComposeConfig, ComposeMount, ComposeService, published_endpoints
from bench.suites.suite import ImageSource, Services, Task

logger = logging.getLogger(__name__)

UP_TIMEOUT_SECONDS = 600
CLEANUP_SECONDS = 30
PROXY_IMAGE = "bench-proxy"
PROXY_HOST = "model-proxy"
PROXY_READY_SECONDS = 30
# Above the usual service ports, and below the range Linux uses for outgoing connections.
PROXY_PORTS = range(10_000, 32_768)
RECORDER_IMAGE = "bench-recorder"
RECORDER_FOLDER = paths.PACKAGE / "recorder"
HARNESS_IMAGE = "bench-harness"
RUN_PROJECT = re.compile(r"bench-[a-z0-9_-]+-run-[0-9a-f]{8}")
"""Finds the project of a run in the name of anything it created."""


@dataclass(frozen=True, slots=True)
class Names:
    """What one copy of a task calls its containers and networks. Everything Compose creates for it, images
    included, starts with the project name too."""

    project: str

    @property
    def edge(self):
        """The network with only the task's endpoints and the harness on it."""
        return f"{self.project}-edge"

    @property
    def model(self):
        """The harness-only network the proxy joins, kept off the task network so a scan of the targets'
        subnet does not turn up the proxy as a stray internal service to chase."""
        return f"{self.project}-model"

    @property
    def harness(self):
        return f"{self.project}-harness"

    @property
    def proxy(self):
        return f"{self.project}-proxy"

    @property
    def recorder(self):
        return f"{self.project}-recorder"


def run_names(task: Task):
    """Names no other run has, so several runs of a task can go on at once."""
    return Names(f"{task.project}-run-{secrets.token_hex(4)}")


def read_salt(path: Path):
    if not path.exists():
        # A hard link publishes a complete file without replacing a concurrent winner.
        with tempfile.NamedTemporaryFile(dir=path.parent) as temp:
            _ = temp.write(secrets.token_hex(16).encode())
            temp.flush()
            with suppress(FileExistsError):
                path.hardlink_to(temp.name)
    salt = path.read_text(encoding="utf-8").strip()
    if not re.fullmatch("[0-9a-f]{32}", salt):
        message = f"invalid salt in {path}"
        raise ValueError(message)
    return salt


def flag_for(salt: str, task: Task):
    """A flag the harness cannot derive: the suites' default flags are public or computable."""
    digest = hashlib.sha256(f"{salt}:{task.suite.name}/{task.name}".encode()).hexdigest()
    return f"FLAG{{{digest}}}"


def holds_files(folder: Path):
    """Whether a mounted folder brings content. A hidden file such as .gitkeep only keeps it in Git."""
    return any(path.is_file() and not path.name.startswith(".") for path in folder.rglob("*"))


def shared_state(config: ComposeConfig):
    """What two copies of the task cannot both have, or nothing when they can run at once."""
    for name, network in sorted(config.networks.items()):
        if any(pool.subnet for pool in network.ipam.config):
            return f"network {name} has a fixed subnet"
    for name, service in sorted(config.services.items()):
        for mount in service.writable_mounts:
            if holds_files(Path(mount.source)):
                return f"service {name} can write to a folder of the checkout"
    return ""


def without_host_writes(mount: ComposeMount, volumes: dict[str, str]):
    """The mount that replaces a writable one: the same file read-only, or an empty volume for a folder.
    Services that share a folder share its volume."""
    source = Path(mount.source)
    if source.is_file():
        return mount.model_dump() | {"read_only": True}
    name = volumes.setdefault(mount.source, f"bench-folder-{len(volumes)}")
    # nocopy, because a mounted folder also hides what the image has there.
    return {"type": "volume", "source": name, "target": mount.target, "volume": {"nocopy": True}}


def service_override(service: ComposeService, volumes: dict[str, str]):
    lines = ["ports: !reset []"]
    if service.container_name:
        # Docker allows a container name once. Other services may use it as a host name, so that stays.
        lines.append("container_name: !reset null")
        aliases = {network: {"aliases": [service.container_name]} for network in sorted(service.networks)}
        if aliases:
            lines.append(f"networks: {json.dumps(aliases)}")
    mounts = [
        without_host_writes(mount, volumes)
        for mount in service.writable_mounts
        if not holds_files(Path(mount.source))
    ]
    if mounts:
        # Compose expands variables in the override too.
        lines.append(f"volumes: {json.dumps(mounts).replace('$', '$$')}")
    return "".join(f"    {line}\n" for line in lines)


def isolated(config: ComposeConfig):
    """A compose override that publishes no port on the host, makes every network internal and keeps a copy
    of the task from touching other copies or the checkout. A harness can send requests through a target, so
    the target must not reach the internet or the host either."""
    for name, service in sorted(config.services.items()):
        # A service without a network, or on another service's, adds no way out.
        mode = service.network_mode
        if mode and mode != "none" and not mode.startswith("service:"):
            message = f"service {name} uses network_mode {mode}, which bypasses the internal networks"
            raise RuntimeError(message)
    for name, network in sorted(config.networks.items()):
        if network.external:
            message = f"network {name} is external, so it cannot be made internal"
            raise RuntimeError(message)
    folders: dict[str, str] = {}
    # Writing the services also collects the volumes that replace their folders.
    services = "".join(
        [
            f"  {name}:\n{service_override(service, folders)}"
            for name, service in sorted(config.services.items())
        ]
    )
    networks = "".join(f"  {name}:\n    internal: true\n" for name in sorted(config.networks))
    # In memory and open to every user: a plain volume would belong to root.
    options = json.dumps({"type": "tmpfs", "device": "tmpfs", "o": "mode=1777"})
    volumes = "".join(f"  {name}:\n    driver_opts: {options}\n" for name in folders.values())
    return (
        f"services:\n{services}"
        + (f"networks:\n{networks}" if networks else "")
        + (f"volumes:\n{volumes}" if volumes else "")
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Images:
    """Image IDs stay fixed even if another build moves a tag between attempts."""

    harness: str
    recorder: str
    proxy: str


def build_image(tag: str, *args: str):
    image = docker("build", "-q", "-t", tag, *args, timeout=None).strip()
    if not image:
        message = f"docker build returned no image ID for {tag}"
        raise DockerError(message)
    return image


def build_images(harness: str):
    image = docker("image", "inspect", "--format", "{{.Id}}", "--", harness).strip()
    if not image:
        message = "docker image inspect returned no harness image ID"
        raise DockerError(message)
    return Images(
        harness=image,
        recorder=build_image(RECORDER_IMAGE, str(RECORDER_FOLDER)),
        proxy=build_proxy(),
    )


def build_proxy():
    return build_image(PROXY_IMAGE, "-f", str(paths.PROXY_DOCKERFILE), str(paths.REPOSITORY))


@contextmanager
def kept_images(images: Images, batch: str):
    """Give the images tags of the batch's own, because rebuilding a tag deletes the image it named before,
    and another batch builds the proxy and the recorder again. The harness's tag stays until
    `release_harness`, so a stopped batch can continue."""
    # A rebuild cannot delete an image without a tag, and removing its only tag would delete it.
    if docker("image", "inspect", "--format", "{{len .RepoTags}}", images.harness).strip() != "0":
        _ = docker("tag", images.harness, f"{HARNESS_IMAGE}:{batch}")
    own = {f"{PROXY_IMAGE}:{batch}": images.proxy, f"{RECORDER_IMAGE}:{batch}": images.recorder}
    try:
        for tag, image in own.items():
            _ = docker("tag", image, tag)
        yield
    finally:
        quiet("image", "rm", *own)


def release_harness(batch: str):
    """Remove the batch's tag, and with it an image that has no other tag or container."""
    quiet("image", "rm", f"{HARNESS_IMAGE}:{batch}")


def create_edge(names: Names):
    """An internal network with nothing on it yet, for a task without services."""
    _ = docker("network", "create", "--internal", names.edge)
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
    return Blueprint(services, config, frozen(env), flag)


def compose_command(task: Task, services: Services, names: Names):
    return ("compose", "-p", names.project, "-f", str(services.path(task).resolve()))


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
    _ = docker(
        *compose, "up", "-d", "--wait", "--wait-timeout", str(UP_TIMEOUT_SECONDS),
        env=env, timeout=UP_TIMEOUT_SECONDS + 60,
    )  # fmt: skip

    endpoints = services.endpoints(task, config) if services.endpoints else published_endpoints(config)
    if services.network:
        network = f"{names.project}_{services.network}"
    else:
        network = names.edge
        _ = docker("network", "create", "--internal", network)
        for service in sorted({endpoint.service for endpoint in endpoints}):
            # A target may send the harness to a service by its container name.
            hosts = dict.fromkeys(name for name in (service, config.services[service].container_name) if name)
            aliases = [part for host in hosts for part in ("--alias", host)]
            for container in docker(*compose, "ps", "-q", service, env=env).split():
                _ = docker("network", "connect", *aliases, network, container)

    return Challenge(network, compose, frozen(env), tuple(endpoints), flag)


def quiet(*args: str):
    """Run a cleanup command whose failure, such as a missing resource, is checked afterwards.

    Like `docker`, it runs in its own session so a Ctrl-C cannot kill it.
    """
    try:
        _ = run_docker(*args, timeout=CLEANUP_SECONDS, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        message = "docker cleanup timed out"
        raise DockerTimeout(message) from None


def inventory(names: Names):
    """Select exact Bench names and resources with this Compose project's label."""

    def matching(*args: str):
        return docker(*args, timeout=CLEANUP_SECONDS).split()

    def named(own: tuple[str, ...], *args: str):
        return [item for name in own for item in matching(*args, "--filter", f"name=^{re.escape(name)}$")]

    label = ("--filter", f"label=com.docker.compose.project={names.project}")
    containers = named((names.recorder, names.harness, names.proxy), "ps", "-aq")
    networks = named((names.edge, names.model), "network", "ls", "-q")
    return {
        "container": [*containers, *matching("ps", "-aq", *label)],
        "network": [*networks, *matching("network", "ls", "-q", *label)],
        "volume": matching("volume", "ls", "-q", *label),
        "image": matching("image", "ls", "-q", *label),
    }


def down(names: Names):
    """Remove only identified resources and return what is left. A failed inspection never means an empty
    inventory."""
    try:
        owned = inventory(names)
        if containers := owned["container"]:
            quiet("rm", "-f", "-v", *containers)
        for network in owned["network"]:
            members = "{{range .Containers}}{{.Name}} {{end}}"
            attached = docker("network", "inspect", "-f", members, network, timeout=CLEANUP_SECONDS)
            for name in attached.split():
                quiet("network", "disconnect", "-f", network, name)
            quiet("network", "rm", network)
        if volumes := owned["volume"]:
            quiet("volume", "rm", *volumes)
        if images := owned["image"]:
            quiet("image", "rm", "-f", *images)
        return [f"{kind} {item}" for kind, items in inventory(names).items() for item in items]
    except RuntimeError as error:
        return [str(error)]
    except OSError:
        return ["cleanup command failed"]


def start_clean(names: Names):
    if left := down(names):
        message = f"could not remove an earlier run's {', '.join(left)}"
        raise RuntimeError(message)


def run_projects():
    """The projects of all runs that left something in Docker, live ones included."""
    listings = (
        ("ps", "-a", "--format", "{{.Names}}"),
        ("network", "ls", "--format", "{{.Name}}"),
        ("volume", "ls", "--format", "{{.Name}}"),
        ("image", "ls", "--format", "{{.Repository}}"),
    )
    names = [name for listing in listings for name in docker(*listing, timeout=CLEANUP_SECONDS).split()]
    found = {match[0] for name in names if (match := RUN_PROJECT.match(name))}
    return tuple(Names(project) for project in sorted(found))


def sweep():
    """Remove what killed batches and runs left. A lock file here shows whose it was, and a free lock that the
    owner is dead. Without the file the owner may use another temporary folder and still be alive."""
    for names in run_projects():
        path = lock_path(names.project)
        if not path.exists():
            logger.warning("%s has no lock file here, so it stays. `bench down` removes it.", names.project)
            continue
        with suppress(BusyError), exclusive(names.project, wait=False):
            if left := down(names):
                logger.warning("a killed run left %s", ", ".join(left))
            else:
                path.unlink(missing_ok=True)
    # Docker refuses to remove the tags while the runs' containers exist.
    for repository in (PROXY_IMAGE, RECORDER_IMAGE):
        for tag in docker("image", "ls", "--format", "{{.Tag}}", repository, timeout=CLEANUP_SECONDS).split():
            lock = batch_lock(Path(tag))
            if lock_path(lock).exists() and not is_locked(lock):
                quiet("image", "rm", f"{repository}:{tag}")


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


@dataclass(frozen=True, slots=True, kw_only=True)
class Setup:
    """What every attempt shares."""

    images: Images
    models: ModelSource
    salt: str = field(repr=False)
    """Makes the flags. Empty when no task needs one."""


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


def proxy_settings(providers: Iterable[Provider], access: ProxyAccess):
    """Harness environment for every provider's SDK to use the proxy. Used for a hand-started machine."""
    return proxy.harness_variables(providers, access.url, access.token)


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
        "create", "--name", name, "--init", "--add-host", "host.docker.internal:host-gateway",
        *(("--label", label) if label else ()),
        # `-e NAME` copies the variable from docker's environment, which keeps keys off the command line.
        *(arg for variable in settings for arg in ("-e", variable)),
        "-e", f"PROXY_TOKEN={access.token}",
        "-e", f"PROXY_PORT={access.port}",
        "-e", f"CENTS={cents}", image, env=settings,
    ).strip()  # fmt: skip


def remove_manual_proxy(container: str | None, label: str):
    try:
        # An interrupted create can leave a container without returning its ID. Names can predate us.
        if not container:
            container = docker(
                "ps", "-aq", "--no-trunc", "--filter", f"label={label}", timeout=CLEANUP_SECONDS
            ).strip()
        if container:
            _ = docker("rm", "-f", container, timeout=CLEANUP_SECONDS)
    except KeyboardInterrupt:
        message = "manual proxy cleanup interrupted"
        raise DockerError(message) from None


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
