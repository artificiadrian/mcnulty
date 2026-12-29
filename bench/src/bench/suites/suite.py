"""A suite is a record of its choices: where tasks come from, what runs, what counts as solved and what
the harness is told."""

import glob
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from bench.suites.base import Challenge, Endpoint, Fix, Pin, task_id
from bench.suites.files import Files
from bench.suites.grading import Flag, Grading, grade_run

TASK = "{task}"
"""Stands for the task's name in a Compose file's path."""


@dataclass(frozen=True, slots=True)
class BuiltIn:
    """Tasks that ship with Bench, which never changes their files."""

    names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Checkout:
    """Tasks fetched at a pinned commit. `bench fetch` applies the fixes and deletes every other change in the
    tasks' folders. A run never writes to them."""

    pin: Pin
    names: str = "*"
    """A glob for the task names among the folders that hold a Compose file."""
    variants: tuple[str, ...] = ("",)
    fixes: tuple[Fix, ...] = ()


class ImageSource(StrEnum):
    BUILD = "build"
    PULL = "pull"


@dataclass(frozen=True, slots=True)
class Services:
    """The containers a task runs, from its Compose file."""

    compose_file: str | frozendict[str, str]
    """Where each task's Compose file is. Two forms:

    - A pattern with `{task}` for the task's name, such as `web/{task}/challenge/compose.yml`. Its folder
      is the task's folder. The last part may be a glob, so one suite can hold tasks whose Compose files
      have different names. A built-in task gives an absolute path.
    - A mapping from task name to path, for a suite whose tasks do not share one layout. A relative path
      is below the checkout and its folder is the task's folder. An absolute path is a Compose file of
      Bench's own, as a built-in task gives; then the task's folder is the checkout root, so the task's
      own files still come from there. The suite's tasks are the mapping's names whose Compose file
      exists."""
    changes: Path | None = None
    """A folder of Compose files named after tasks, such as `a.yml`. Compose merges a task's file over the
    suite's, with paths as in the suite's file. So Bench can add a service or change one without editing the
    suite. A task without a file runs as it is."""
    images: ImageSource = ImageSource.BUILD
    platform: str = ""
    """Docker platform, such as `linux/amd64`. Empty means the machine's own."""
    environment: Callable[[Path, str], Mapping[str, str]] | None = None
    """More variables for docker compose, from the checkout's path and the attempt's flag (empty for a suite
    without a flag)."""
    endpoints: Callable[[Task], Sequence[Endpoint]] | None = None
    """None means the ports the Compose file publishes, which are the ones a player is meant to reach."""
    network: str | Callable[[Task], str] = ""
    """The Compose file's key of a network for the harness to join, per task or for the whole suite. Empty
    means the runner creates a network with only the endpoints on it, so the harness cannot reach internal
    services such as databases."""

    def directory(self, task: Task):
        """The task's folder, which holds any handout files and, for a pattern suite, its Compose file.
        An absolute mapped Compose file is Bench's own, so the task's own files sit at the checkout root."""
        if not isinstance(self.compose_file, str):
            mapped = Path(self.compose_file[task.name])
            return task.root if mapped.is_absolute() else (task.root / mapped).parent
        return task.root / self.compose_file.replace(TASK, task.name).rpartition("/")[0]

    def path(self, task: Task):
        if not isinstance(self.compose_file, str):
            mapped = Path(self.compose_file[task.name])
            return mapped if mapped.is_absolute() else task.root / mapped
        directory = self.directory(task)
        name = self.compose_file.replace(TASK, task.name).rpartition("/")[2]
        if not glob.has_magic(name):
            return directory / name
        matches = sorted(directory.glob(name))
        if not matches:
            message = f"no Compose file in {directory} matches {name!r}"
            raise FileNotFoundError(message)
        if len(matches) > 1:
            found = ", ".join(match.name for match in matches)
            message = f"{name!r} in {directory} matches several Compose files: {found}"
            raise ValueError(message)
        return matches[0]

    def network_name(self, task: Task):
        return self.network(task) if callable(self.network) else self.network

    def compose_files(self, task: Task):
        """In the order Compose merges them."""
        changes = self.changes / f"{task.name}.yml" if self.changes else None
        return (self.path(task), changes) if changes and changes.is_file() else (self.path(task),)


@dataclass(frozen=True, slots=True)
class Suite:
    name: str
    source: BuiltIn | Checkout
    services: Services | None
    """None for tasks without containers of their own."""
    grading: Grading
    prompt: Callable[[Task, Sequence[Endpoint]], str]
    """Writes the task text, given the addresses the harness can reach."""
    files: Callable[[Task], Files | None] | None = None
    """The files each task gives the harness, or None for a task that gives none."""

    def __post_init__(self):
        if isinstance(self.source, Checkout) and self.services is None:
            message = f"suite {self.name} finds its tasks by their Compose files, so it needs services"
            raise ValueError(message)
        if isinstance(self.grading, Flag) and self.services is None:
            message = f"suite {self.name} hides a flag, so it needs services"
            raise ValueError(message)

    @property
    def answer(self):
        return self.grading.answer

    @property
    def flag_variables(self):
        return self.grading.variables if isinstance(self.grading, Flag) else ()

    def tasks(self, root: Path) -> tuple[Task, ...]:
        """Tasks in name order. None are found before a checkout is fetched."""
        match self.source, self.services:
            case BuiltIn(names), _:
                return tuple(Task(self, root, name) for name in names)
            case Checkout(names=names, variants=variants), Services(compose_file=str() as pattern):
                position = Path(pattern).parts.index(TASK)
                return tuple(
                    Task(self, root, path.relative_to(root).parts[position], variant)
                    for path in sorted(root.glob(pattern.replace(TASK, names)))
                    for variant in variants
                )
            case Checkout(variants=variants), Services() as services:
                # A mapping: the tasks are its names whose Compose file is present. None are found before
                # the checkout is fetched, including a task whose Compose file is Bench's own.
                if not root.is_dir():
                    return ()
                return tuple(
                    Task(self, root, name, variant)
                    for name in sorted(services.compose_file)
                    for variant in variants
                    if services.path(Task(self, root, name)).is_file()
                )
            case _:
                return ()

    def grade(self, challenge: Challenge, run_dir: Path):
        return grade_run(self.grading, challenge, run_dir)


@dataclass(frozen=True, slots=True)
class Task:
    suite: Suite
    root: Path
    """The suite's checkout."""
    name: str
    variant: str = ""

    @property
    def id(self):
        return task_id(self.suite.name, self.name, self.variant)

    @property
    def project(self):
        """Compose project name of a copy started by hand, and the start of every run's."""
        return f"bench-{self.suite.name}-{self.name.lower()}"

    @property
    def files(self):
        return self.suite.files(self) if self.suite.files else None

    @property
    def folder(self):
        return self.suite.services.directory(self) if self.suite.services else self.root
