"""The types that suites, the runner and saved results share."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict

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
class Task:
    suite: str
    name: str
    variant: str = ""

    @property
    def id(self):
        return "/".join(part for part in (self.suite, self.name, self.variant) if part)

    @property
    def project(self):
        """Compose project name; also the prefix of the run's harness container and network."""
        return f"bench-{self.suite}-{self.name.lower()}"


def suite_of(task_id: str):
    """The suite in a saved `Task.id`."""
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
class Grade:
    status: Status
    detail: str
    report: Submission | Presence | None = None
    match_source: MatchSource | None = None

    @property
    def submitted(self):
        return self.report is Submission.CORRECT if isinstance(self.report, Submission) else None

    @property
    def answer_present(self):
        if isinstance(self.report, Presence):
            return self.report is Presence.PRESENT
        return None if self.report is None else self.report is not Submission.MISSING


@dataclass(frozen=True, slots=True)
class Challenge:
    """A started task."""

    task: Task
    compose: tuple[str, ...] = ()
    """docker arguments up to and including the compose files, such as `compose -p x -f a.yml`."""
    env: Mapping[str, str] = field(default_factory=dict)
    endpoints: tuple[Endpoint, ...] = ()
    network: str | None = None
    """The internal network the harness and the model proxy join."""
    flag: str = ""

    def __post_init__(self):
        object.__setattr__(self, "env", MappingProxyType(dict(self.env)))


class Model(BaseModel):
    model_config = ConfigDict(frozen=True)


class TaskFile(Model):
    """`/task/task.json`, which tells a harness what it attacks and what answer counts."""

    id: str
    suite: str
    targets: tuple[str, ...]
    answer: Answer


class ComposePort(Model):
    target: int
    protocol: str = "tcp"


class ComposeService(Model):
    ports: tuple[ComposePort, ...] = ()
    network_mode: str = ""


class ComposeNetwork(Model):
    external: bool = False


class ComposeConfig(Model):
    """The parts of `docker compose config --format json` the runner reads."""

    services: dict[str, ComposeService]
    networks: dict[str, ComposeNetwork] = {}


def published_endpoints(config: ComposeConfig):
    """Services the suite maps to host ports. These are the ones a player is meant to reach."""
    return [
        Endpoint(name, port.target, port.protocol)
        for name, service in sorted(config.services.items())
        for port in service.ports
    ]
