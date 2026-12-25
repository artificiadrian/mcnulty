"""The types that suites, the runner and saved results share."""

from collections.abc import Callable
from dataclasses import dataclass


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
