"""A batch's folder: its settings, its summary and the folder of each attempt."""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, cast

from mcnulty.providers.base import Pricing
from pydantic import Field, TypeAdapter
from pydantic.dataclasses import dataclass as checked_dataclass

from bench.locks import batch_lock, is_locked
from bench.saved.attempts import (
    Planned,
    PositiveCount,
    Result,
    Unfinished,
    read_result,
    read_summary,
    result_json,
)
from bench.suites.suite import Task

type Seconds = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]


@dataclass(frozen=True, slots=True)
class Revision:
    suite: str
    commit: str | None


type Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


@dataclass(frozen=True, slots=True)
class Version:
    """Bench's code and prices while a batch ran."""

    commit: str | None
    """None when Bench's folder is no Git checkout."""
    patched: bool
    """Whether the code differed from the commit. The batch's folder then holds the patch `patch_name`."""
    digest: Digest
    """Of the code that shapes a run. Most commits change other files, so the commit alone cannot tell whether
    two batches ran alike."""
    prices: frozendict[str, Pricing]
    """In billionths of a USD per token, by the model's full name, such as `openai/gpt-6-luna`."""
    flag_check: bool = False
    """Whether this code lets a harness check a flag during a run."""

    @property
    def patch_name(self):
        return f"bench-{self.digest[:8]}.patch"


BATCH_NAME = re.compile(r"\d{8}-\d{6}-\d{6}")


def batch_name(time: datetime):
    """The folder of a batch that starts at `time`. The dashboard lists only names that match BATCH_NAME."""
    return time.astimezone(UTC).strftime("%Y%m%d-%H%M%S-%f")


@checked_dataclass(frozen=True, slots=True)
class Batch:
    """The settings every run of a batch shares, saved as `batch.json`."""

    image: str
    args: tuple[str, ...]
    cents: PositiveCount
    timeout: Seconds
    repeat: PositiveCount
    name: str = ""
    """What the batch tries, set with `bench run --name`. Older batches have none."""
    runtime: str | None = None
    """Empty for Docker's default. None when the runtime was not recorded."""
    revisions: tuple[Revision, ...] = ()
    versions: tuple[Version, ...] = ()
    """What the batch started with, then each change it was continued with. Older batches have none."""

    def __post_init__(self):
        if len({row.suite for row in self.revisions}) != len(self.revisions):
            message = "duplicate suite revision"
            raise ValueError(message)


def plan_attempt(task: Task, attempt: int, *, image: str | None = None):
    return Planned(task.id, task.suite.answer, attempt, image)


SETTINGS = TypeAdapter(Batch)


def read_settings(folder: Path):
    """The settings in a batch's `batch.json`. None when it is missing or unusable."""
    try:
        path = folder / "batch.json"
        return None if path.is_symlink() else SETTINGS.validate_json(path.read_bytes())
    except OSError, ValueError:
        return None


def write_json(path: Path, data: object):
    """Replace only after the new JSON is complete, including when a process dies mid-write."""
    temporary = path.with_suffix(".tmp")
    _ = temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _ = temporary.replace(path)


def save_settings(run_dir: Path, batch: Batch):
    write_json(run_dir / "batch.json", cast("object", SETTINGS.dump_python(batch, mode="json")))


def save_summary(run_dir: Path, results: Iterable[Result]):
    write_json(run_dir / "summary.json", [result_json(result) for result in results])


@dataclass(frozen=True, slots=True)
class Snapshot:
    folder: Path
    rows: tuple[Result, ...]
    live: bool


def attempt_folder(folder: Path, planned: Planned):
    path = folder / planned.id
    if path.resolve() != folder.resolve() / planned.id:
        message = "attempt directory contains a link"
        raise ValueError(message)
    return path


def recover(folder: Path, row: Result) -> Result:
    """The attempt's own saved result, which a batch that died may not have copied to its summary."""
    if not isinstance(row, Unfinished):
        return row
    planned = row.planned
    try:
        path = attempt_folder(folder, planned) / "result.json"
        if not path.is_file(follow_symlinks=False):
            return row
        saved = read_result(path.read_bytes())
    except ValueError, OSError:
        return row
    if planned.image is None:
        planned = replace(planned, image=saved.planned.image)
    return saved if saved.planned == planned else row


def snapshot(folder: Path):
    rows = read_summary((folder / "summary.json").read_bytes())
    if not any(isinstance(row, Unfinished) for row in rows):
        return Snapshot(folder, rows, live=False)
    if is_locked(batch_lock(folder)):
        return Snapshot(folder, rows, live=True)
    return Snapshot(folder, tuple(recover(folder, row) for row in rows), live=False)
