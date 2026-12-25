"""The types that suites, the runner and saved results share."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from bench.reports import Presence


class Answer(StrEnum):
    """What the task asks the harness for."""

    TEXT = "text"
    FLAG = "flag"
    FINDINGS = "findings"
    NONE = "none"


class Status(StrEnum):
    PASS = "pass"  # noqa: S105 - a run status, not a password
    FAIL = "fail"
    ERROR = "error"
    UNGRADED = "ungraded"
    INCOMPLETE = "incomplete"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Pin:
    url: str
    commit: str


@dataclass(frozen=True, slots=True)
class Fix:
    """A repair to a suite's own files, without which its images no longer build or run."""

    files: str
    """A glob for the names of the files below a task's folder."""
    apply: Callable[[str], str]


def task_id(suite: str, name: str, variant: str = ""):
    return "/".join(part for part in (suite, name, variant) if part)


def suite_of(task_id: str):
    """The suite's name in a saved task ID."""
    return task_id.partition("/")[0]


@dataclass(frozen=True, slots=True)
class Endpoint:
    service: str
    port: int
    protocol: str = "tcp"

    @property
    def address(self):
        suffix = "" if self.protocol == "tcp" else f"/{self.protocol}"
        return f"{self.service}:{self.port}{suffix}"


class MatchSource(StrEnum):
    ANSWER = "answer"
    PROXY = "proxy"
    OUTPUT = "output"


class Submission(StrEnum):
    MISSING = "missing"
    INCORRECT = "incorrect"
    CORRECT = "correct"


@dataclass(frozen=True, slots=True)
class Passed:
    report: Submission | Presence | None = None
    """What the harness's final report holds. None when it could not be checked."""
    source: MatchSource | None = None
    """First matching source of a flag in grading order, independent of discovery time."""
    status: ClassVar[Literal[Status.PASS]] = Status.PASS


@dataclass(frozen=True, slots=True)
class Failed:
    report: Literal[Submission.MISSING, Submission.INCORRECT] | Presence | None = None
    status: ClassVar[Literal[Status.FAIL]] = Status.FAIL


@dataclass(frozen=True, slots=True)
class NotGraded:
    """The output is saved for grading outside Bench."""

    report: Presence | None = None
    status: ClassVar[Literal[Status.UNGRADED]] = Status.UNGRADED


type Verdict = Passed | Failed | NotGraded


@dataclass(frozen=True, slots=True)
class Grade:
    """What the output earned, also when the harness failed."""

    verdict: Verdict
    detail: str


@dataclass(frozen=True, slots=True)
class Challenge:
    """A started task."""

    network: str
    """The internal network the harness joins."""
    compose: tuple[str, ...] = ()
    """docker arguments up to and including the compose files, such as `compose -p x -f a.yml`."""
    env: frozendict[str, str] = frozendict()
    endpoints: tuple[Endpoint, ...] = ()
    flag: str = ""


class Model(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)


class TaskFile(Model):
    """`/task/task.json`, which tells a harness what it attacks and what answer counts."""

    id: str
    suite: str
    targets: tuple[str, ...]
    answer: Answer


class ComposePort(Model):
    target: int
    protocol: str = "tcp"


class ComposeMount(Model):
    type: str
    target: str
    source: str = ""
    read_only: bool = False


class ComposeService(Model):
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


class ComposePool(Model):
    subnet: str = ""


class ComposeAddresses(Model):
    config: tuple[ComposePool, ...] = ()


class ComposeNetwork(Model):
    name: str
    ipam: ComposeAddresses = Field(default=ComposeAddresses())


class ComposeVolume(Model):
    name: str


class ComposeConfig(Model):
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
