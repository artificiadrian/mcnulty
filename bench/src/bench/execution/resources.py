import hashlib
import re
import secrets
import subprocess
import tempfile
from collections.abc import Iterable, Mapping, MutableMapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, sleep
from types import MappingProxyType

from mcnulty.providers.base import Provider

from bench import paths
from bench.checkouts import reset_folder
from bench.docker import DockerError, DockerTimeout, docker, run_docker
from bench.proxy import config as proxy
from bench.suites.base import Challenge, ComposeConfig, published_endpoints
from bench.suites.suite import Checkout, ImageSource, Services, Task

UP_TIMEOUT_SECONDS = 600
CLEANUP_SECONDS = 30
PROXY_IMAGE = "bench-proxy"
PROXY_HOST = "model-proxy"
PROXY_READY_SECONDS = 30
# Above the usual service ports, and below the range Linux uses for outgoing connections.
PROXY_PORTS = range(10_000, 32_768)
RECORDER_IMAGE = "bench-recorder"
RECORDER_FOLDER = paths.PACKAGE / "recorder"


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


def isolated(config: ComposeConfig):
    """A compose override that publishes no port on the host and makes every network internal. A harness
    can send requests through a target, so the target must not reach the internet or the host either."""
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
    services = "".join(f"  {name}:\n    ports: !reset []\n" for name in sorted(config.services))
    networks = "".join(f"  {name}:\n    internal: true\n" for name in sorted(config.networks))
    return f"services:\n{services}" + (f"networks:\n{networks}" if networks else "")


def edge_network(task: Task):
    return f"{task.project}-edge"


def model_network(task: Task):
    """The harness-only network the proxy joins, kept off the task network so a scan of the targets'
    subnet does not turn up the proxy as a stray internal service to chase."""
    return f"{task.project}-model"


def harness_name(task: Task):
    return f"{task.project}-harness"


def proxy_name(task: Task):
    return f"{task.project}-proxy"


def recorder_name(task: Task):
    return f"{task.project}-recorder"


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


def create_edge(task: Task):
    """An internal network with nothing on it yet, for a task without services."""
    network = edge_network(task)
    _ = docker("network", "create", "--internal", network)
    return Challenge(network)


def compose_environment(task: Task, services: Services, flags: Mapping[str, str]):
    """Variables for docker compose, on top of the runner's own environment."""
    platform = {"DOCKER_DEFAULT_PLATFORM": services.platform} if services.platform else {}
    return platform | dict(services.environment(task.root) if services.environment else {}) | dict(flags)


def up(task: Task, salt: str, work_dir: Path):
    """Start the challenge and the network the harness joins. Call `down` afterwards, also on error."""
    suite, services = task.suite, task.suite.services
    if services is None:
        return create_edge(task)
    flag = flag_for(salt, task) if suite.flag_variables else ""
    flags = dict.fromkeys(suite.flag_variables, flag)
    env = compose_environment(task, services, flags)
    base = ("compose", "-p", task.project, "-f", str(services.path(task).resolve()))
    config = ComposeConfig.model_validate_json(docker(*base, "config", "--format", "json", env=env))
    override = work_dir / "isolated.yml"
    _ = override.write_text(isolated(config), encoding="utf-8")
    compose = (*base, "-f", str(override))

    if isinstance(suite.source, Checkout) and suite.source.patch:
        suite.source.patch(task.folder)
    # Without a build here, the next command pulls the images.
    if services.images is ImageSource.BUILD:
        build_args = [part for name in flags for part in ("--build-arg", f"{name}={flag}")]
        _ = docker(*compose, "build", *build_args, env=env, timeout=None)
    _ = docker(
        *compose, "up", "-d", "--wait", "--wait-timeout", str(UP_TIMEOUT_SECONDS),
        env=env, timeout=UP_TIMEOUT_SECONDS + 60,
    )  # fmt: skip

    endpoints = services.endpoints(task, config) if services.endpoints else published_endpoints(config)
    network = services.network(task) if services.network else None
    if network is None:
        network = edge_network(task)
        _ = docker("network", "create", "--internal", network)
        for service in sorted({endpoint.service for endpoint in endpoints}):
            for container in docker(*compose, "ps", "-q", service, env=env).split():
                _ = docker("network", "connect", "--alias", service, network, container)

    return Challenge(network, compose, env, tuple(endpoints), flag)


def quiet(*args: str):
    """Run a cleanup command whose failure, such as a missing resource, is checked afterwards.

    Like `docker`, it runs in its own session so a Ctrl-C cannot kill it.
    """
    try:
        _ = run_docker(*args, timeout=CLEANUP_SECONDS, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        message = "docker cleanup timed out"
        raise DockerTimeout(message) from None


def inventory(task: Task, *, compose: bool):
    """Select exact Bench names and resources with this Compose project's label."""
    containers = (recorder_name(task), harness_name(task), proxy_name(task))
    networks = (edge_network(task), model_network(task))

    def matching(*args: str):
        return docker(*args, timeout=CLEANUP_SECONDS).split()

    def named(names: tuple[str, ...], *args: str):
        return [item for name in names for item in matching(*args, "--filter", f"name=^{re.escape(name)}$")]

    found = {
        "container": named(containers, "ps", "-aq"),
        "network": named(networks, "network", "ls", "-q"),
    }
    if compose:
        label = f"label=com.docker.compose.project={task.project}"
        found["container"] += matching("ps", "-aq", "--filter", label)
        for kind in ("network", "volume", "image"):
            found.setdefault(kind, []).extend(matching(kind, "ls", "-q", "--filter", label))
    return found


def down(task: Task):
    """Remove only identified resources. A failed inspection never means an empty inventory."""
    compose = task.suite.services is not None
    try:
        owned = inventory(task, compose=compose)
        if containers := owned["container"]:
            quiet("rm", "-f", "-v", *containers)
        for network in owned["network"]:
            names = "{{range .Containers}}{{.Name}} {{end}}"
            attached = docker("network", "inspect", "-f", names, network, timeout=CLEANUP_SECONDS)
            for name in attached.split():
                quiet("network", "disconnect", "-f", network, name)
            quiet("network", "rm", network)
        if volumes := owned.get("volume"):
            quiet("volume", "rm", *volumes)
        if images := owned.get("image"):
            quiet("image", "rm", "-f", *images)
        remaining = inventory(task, compose=compose)
        left = [f"{kind} {item}" for kind, items in remaining.items() for item in items]
        checkout = isinstance(task.suite.source, Checkout)
        if checkout and reset_folder(task.root, task.folder, task.suite.name):
            left.append("dirty checkout")
    except RuntimeError as error:
        return [str(error)]
    except subprocess.TimeoutExpired:
        return ["checkout reset timed out"]
    except OSError:
        return ["cleanup command failed"]
    return left


def start_clean(task: Task):
    if left := down(task):
        message = f"could not remove an earlier run's {', '.join(left)}"
        raise RuntimeError(message)


@dataclass(frozen=True, slots=True)
class ModelSource:
    """The providers Bench offers, and the settings with which its proxy reaches them."""

    providers: tuple[Provider, ...]
    settings: Mapping[str, str] = field(repr=False)
    """Keys and base URLs by variable. Only the proxy's container receives them."""


def take_model_source(providers: tuple[Provider, ...], environ: MutableMapping[str, str]):
    """Move the providers' settings out of `environ`, so no program Bench starts can inherit a key."""
    names = [name for provider in providers for name in (provider.key_variable, provider.url_variable)]
    return ModelSource(
        providers, MappingProxyType({name: environ.pop(name) for name in names if name in environ})
    )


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
