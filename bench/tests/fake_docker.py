"""A Docker for tests. It keeps containers, networks, volumes and images as state and answers each command
from it, so a test states only what differs and checks what is left."""

import io
import os
import re
import tarfile
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from subprocess import PIPE, CompletedProcess, TimeoutExpired
from types import SimpleNamespace
from typing import IO, BinaryIO, final

from bench.capture.timeline import TARGET_EVENTS, Source
from bench.docker import NO_VARIABLES
from bench.execution.compose_config import ComposeConfig
from bench.execution.names import RUN_PROJECT
from bench.locks import is_locked

type WriteOutput = Callable[[object, Mapping[str, str]], None]
type Problem = int | type[BaseException]
"""An exit code, or what interrupts Bench while the command runs."""

COMPOSE_PROJECT = "com.docker.compose.project"


def write_output(stdout: object, files: Mapping[str, str]):
    """Stream `files` under out/workspace/ as `docker cp NAME:/out -` does, to the descriptor a fake docker
    receives as its stdout."""
    assert isinstance(stdout, int)
    with os.fdopen(os.dup(stdout), "wb") as stream, tarfile.open(fileobj=stream, mode="w|") as archive:
        for folder in ("out", "out/workspace"):
            entry = tarfile.TarInfo(folder)
            entry.type = tarfile.DIRTYPE
            entry.mode = 0o755
            archive.addfile(entry)
        for name, text in files.items():
            data = text.encode()
            entry = tarfile.TarInfo(f"out/{name}")
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))


def options(args: tuple[str, ...], name: str):
    return [value for flag, value in pairwise(args) if flag == name]


def check_owner(name: str):
    """A run's parts belong to whoever holds its lock."""
    if run := RUN_PROJECT.match(name):
        assert is_locked(run[0]), f"{name} was removed without the run's lock"


@dataclass(frozen=True, slots=True)
class Container:
    name: str
    image: str = ""
    options: tuple[str, ...] = ()
    command: tuple[str, ...] = ()
    """What follows the image."""
    files: dict[str, str] = field(default_factory=dict)
    """The text of each file that was copied in, by its path."""


@dataclass(frozen=True, slots=True)
class Call:
    step: str
    args: tuple[str, ...]
    env: Mapping[str, str]
    """What the command got on top of Bench's own environment."""
    timeout: float | None


@final
class FakeDocker:
    def __init__(self):
        self.images = {
            "fixture": "harness-id",
            "proxy": "proxy-id",
            "recorder": "recorder-id",
            "gateway": "gateway-id",
        }
        """The ID behind each tag. The tests' `SETUP` uses these IDs."""
        self.containers: dict[str, Container] = {}
        self.networks: dict[str, set[str]] = {}
        """The containers on each network."""
        self.volumes: set[str] = set()
        self.labels: dict[str, str] = {}
        """The one label of a container, network, volume or image that has any."""

        self.version = "29.0.0"
        self.exit_code: int | None = 0
        """The harness's. None when it never ends."""
        self.output: dict[str, str] = {}
        """What the harness leaves in /out."""
        self.logs: dict[str, bytes] = {}
        """By the last word of the container's name, such as `proxy`."""
        self.report = ""
        """What the proxy writes to stderr."""
        self.config = '{"services": {}}'
        """What Compose makes of the task's file."""
        self.verdict = ""
        """What a grader inside the target prints."""
        self.events: tuple[str, ...] = ()
        """Docker's own events while the harness runs."""
        self.recorder_errors = b""
        """What the traffic recorder writes to stderr."""

        self.problems: dict[str, list[Problem]] = {}
        self.calls: list[Call] = []
        self.created: list[Container] = []
        self.followed: list[list[str]] = []
        self.refused: list[str] = []

    def fail(self, step: str, *problems: Problem):
        """Let the next calls of a step fail, one for each problem. Later calls work."""
        self.problems[step] = list(problems)

    @property
    def steps(self):
        """The commands in order, each with the last word of the name it is about: `create harness`."""
        return [call.step for call in self.calls]

    def called(self, step: str):
        return [call for call in self.calls if call.step == step]

    def run_docker(
        self,
        *args: str,
        timeout: float | None,
        env: Mapping[str, str] = NO_VARIABLES,
        stdout: BinaryIO | int = PIPE,
        stderr: int = PIPE,  # pyright: ignore[reportUnusedParameter] - it has the real function's parameters
        stdin: BinaryIO | None = None,
    ):
        """Failures print PRIVATE text, which must never reach a result, a log or the user."""
        step = self.step(args)
        self.calls.append(Call(step, args, env, timeout))
        assert timeout or "build" in args, "only a build may take any time"
        queued = self.problems.get(step)
        problem = queued.pop(0) if queued else 0
        refused = CompletedProcess(args, 1, "PRIVATE_OUT", "PRIVATE_ERR")
        # A transfer that fails may have sent a part already.
        if problem == 1 and args[0] not in {"cp", "logs"}:
            self.refused.append(step)
            return refused
        try:
            answer = self.answer(args, stdout, stdin)
        except KeyError:
            return refused
        # Docker finishes a command even when its client is gone.
        if problem is TimeoutExpired or (args[0] == "wait" and self.exit_code is None):
            raise TimeoutExpired(args, timeout or 0, "PRIVATE_OUT", "PRIVATE_ERR") from OSError(
                "PRIVATE_NEST"
            )
        if not isinstance(problem, int):
            raise problem
        return CompletedProcess(args, problem, answer, self.report if step == "logs proxy" else "")

    @contextmanager
    def Popen(self, command: list[str], *, start_new_session: bool):
        """The proxy's log that `bench proxy` shows until Ctrl-C."""
        assert start_new_session, "Ctrl-C would cut the log"
        killed: list[bool] = []
        try:
            yield SimpleNamespace(
                wait=lambda: self.run_docker(*command[1:], timeout=float("inf")).returncode,
                kill=lambda: killed.append(True),
            )
        finally:
            assert killed or "stop proxy" not in self.refused, "the log goes on as long as the proxy does"

    @contextmanager
    def follow(
        self,
        source: Source,
        command: list[str],
        handle: Callable[[str], None],
        _timeline: object,
        _copy: Path | None = None,
        errors: IO[bytes] | None = None,
    ):
        self.followed.append(command)
        if errors:
            _ = errors.write(self.recorder_errors)
        if source is TARGET_EVENTS:
            for line in self.events:
                handle(line)
        yield

    def step(self, args: tuple[str, ...]):
        if args[0] == "compose":
            return f"compose {next(arg for arg in args if arg in {'build', 'config', 'up', 'ps', 'exec'})}"
        words = args[: 2 if args[0] in {"image", "network", "volume"} else 1]
        if words == ("network", "create"):
            names = [args[-1]]
        else:
            names = options(args, "--name") or [
                arg for arg in args if arg.partition(":")[0] in self.containers
            ]
        names = names or [arg for arg in args if arg in self.networks]
        return " ".join([*words, *(name.rpartition("-")[2] for name in names[:1])])

    def answer(self, args: tuple[str, ...], stdout: BinaryIO | int, stdin: BinaryIO | None) -> str:
        """Raises KeyError for a name Docker does not know, which it refuses."""
        match args[0], args[1]:
            case "version", _:
                return self.version
            case "compose", _:
                return self.compose(args)
            case "build", _:
                [tag] = options(args, "-t")
                return self.images.setdefault(tag, f"sha256:{tag}")
            case "tag", image:
                self.images[args[2]] = image
            case "create", _:
                return self.create(args)
            case "start" | "stop" | "exec", _:
                _ = self.container(args)
            case "inspect", _:
                return "10.0.0.2"
            case "wait", _:
                _ = self.container(args)
                return str(self.exit_code)
            case "logs", _:
                log = self.logs.get(self.container(args).name.rpartition("-")[2], b"")
                if not isinstance(stdout, int):
                    _ = stdout.write(log)
            case "cp", source:
                self.copy(source, args[2], stdout, stdin)
            case "ps", _:
                return self.listed(args, self.containers)
            case "rm", _:
                for name in args[1:]:
                    if name in self.containers:
                        self.remove(name)
            case "image", action:
                return self.image(action, args)
            case "volume", action:
                if action == "ls":
                    return self.listed(args, self.volumes)
                self.volumes -= set(args)
            case "network", action:
                return self.network(action, args)
            case _:
                raise NotImplementedError(args)
        return ""

    def container(self, args: tuple[str, ...]):
        return self.containers[next((arg for arg in args if arg in self.containers), args[-1])]

    def listed(self, args: tuple[str, ...], names: Iterable[str]):
        filters = [value.partition("=")[::2] for value in options(args, "--filter")]
        patterns = [value for key, value in filters if key == "name"]
        labels = [value for key, value in filters if key == "label"]
        return "\n".join(
            name
            for name in names
            if (not patterns or any(re.search(pattern, name) for pattern in patterns))
            and all(self.labels.get(name) == label for label in labels)
        )

    def create(self, args: tuple[str, ...]):
        [name] = options(args, "--name")
        if name in self.containers:
            raise KeyError(name)
        [index, *_] = [index for index, arg in enumerate(args) if arg in self.images.values()]
        for network in options(args, "--network"):
            self.networks[network].add(name)
        for label in options(args, "--label"):
            self.labels[name] = label
        container = Container(name, args[index], args[1:index], args[index + 1 :])
        self.containers[name] = container
        self.created.append(container)
        return name

    def remove(self, name: str):
        check_owner(name)
        del self.containers[name]
        for members in self.networks.values():
            members.discard(name)

    def copy(self, source: str, target: str, stdout: BinaryIO | int, stdin: BinaryIO | None):
        if target == "-":
            _ = self.containers[source.partition(":")[0]]
            write_output(stdout, self.output)
            return
        name, _, folder = target.partition(":")
        files = self.containers[name].files
        if source == "-":
            with tarfile.open(fileobj=stdin) as archive:
                files.update({entry.name: f"{oct(entry.mode)} {entry.isdir()}" for entry in archive})
            return
        # `folder/.` copies what is in the folder, and `folder` the folder itself.
        root = Path(source) if source.endswith("/.") else Path(source).parent
        for path in Path(source).rglob("*"):
            files[f"{folder.rstrip('/')}/{path.relative_to(root)}"] = path.read_text(encoding="utf-8")

    def image(self, action: str, args: tuple[str, ...]):
        if action == "inspect":
            image = self.images.get(args[-1], args[-1])
            tags = [tag for tag, found in self.images.items() if found == image]
            if not tags:
                raise KeyError(image)
            return f"{image} {len(tags)}"
        if action == "ls" and "{{.Tag}}" in args:
            parts = [tag.partition(":") for tag in self.images]
            return "\n".join(tag for repository, _, tag in parts if repository == args[-1])
        if action == "ls":
            return self.listed(args, self.images)
        for tag in args:
            _ = self.images.pop(tag, None)
        return ""

    def network(self, action: str, args: tuple[str, ...]):
        if action == "ls":
            return self.listed(args, self.networks)
        if action == "create":
            self.networks[args[-1]] = set()
            return args[-1]
        if action in {"connect", "disconnect"}:
            members = self.networks[args[-2]]
            _ = (members.add if action == "connect" else members.remove)(self.containers[args[-1]].name)
            return ""
        members = self.networks[args[-1]]
        if action == "inspect":
            return " ".join(members)
        check_owner(args[-1])
        if members:
            raise KeyError
        del self.networks[args[-1]]
        return ""

    def compose(self, args: tuple[str, ...]):
        [project] = options(args, "-p")
        config = ComposeConfig.model_validate_json(self.config)
        label = f"{COMPOSE_PROJECT}={project}"
        if "config" in args:
            return self.config
        if "exec" in args:
            return self.verdict
        if "build" in args:
            self.images |= {f"{project}-{service}": f"sha256:{service}" for service in config.services}
            self.labels |= {f"{project}-{service}": label for service in config.services}
        if "ps" in args:
            return self.containers[f"{project}-{args[-1]}-1"].name
        if "up" in args:
            names = [f"{project}-{service}-1" for service in config.services]
            self.containers |= {name: Container(name) for name in names if name not in self.containers}
            self.networks |= {network.name: set(names) for network in config.networks.values()}
            self.volumes |= {volume.name for volume in config.volumes.values()}
            parts = (*names, *self.networks, *self.volumes)
            self.labels |= {name: label for name in parts if name.startswith(project)}
        return ""
