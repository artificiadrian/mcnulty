"""The files a task gives the harness, such as the source code that players of a CTF received."""

import re
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass
from fnmatch import fnmatchcase
from os import SEEK_END
from pathlib import Path
from typing import BinaryIO

from bench.contract import INSTRUCTIONS
from bench.records import Record
from bench.reports import open_report
from bench.suites.grading import contains

TOP = Path()
FLAG_SHAPE = re.compile(rb"[\w-]*\{[^{}]+\}")


class GivenFile(Record):
    name: str
    size: int


class FilesError(RuntimeError):
    """A task's files would spoil the run, such as by holding its flag."""


@dataclass(frozen=True, slots=True)
class Files:
    folder: Path
    without: tuple[str, ...] = ()
    """Globs for the names of files and folders the harness must not see, such as solutions and flags."""


def iter_paths(files: Files, folder: Path) -> Iterator[Path]:
    """What the harness gets of `folder`. All paths are relative to the task's folder."""
    root = files.folder.resolve(strict=True)
    for item in sorted((root / folder).iterdir()):
        path = item.relative_to(root)
        if any(fnmatchcase(path.name, glob) for glob in files.without):
            continue
        if path == Path(INSTRUCTIONS):
            message = f"the task's {INSTRUCTIONS} would replace Bench's"
            raise FilesError(message)
        if item.is_symlink() and not item.resolve().is_relative_to(root):
            message = f"{path} links to a place outside the task's files"
            raise FilesError(message)
        yield path
        if item.is_dir(follow_symlinks=False):
            yield from iter_paths(files, path)


def iter_containing(files: Files, needle: bytes):
    """The files that hold exactly these bytes. Misses what is encoded or inside an archive."""
    return (path for path in iter_paths(files, TOP) if contains(files.folder / path, needle))


def list_files(files: Files, flag: str):
    """Each file the harness gets, with its size in bytes. A run whose files hold its flag proves nothing."""
    if flag and (path := next(iter_containing(files, flag.encode()), None)):
        message = f"the task's file {path} holds this run's flag"
        raise FilesError(message)
    paths = (path for path in iter_paths(files, TOP) if (files.folder / path).is_file(follow_symlinks=False))
    return tuple(GivenFile(name=str(path), size=(files.folder / path).stat().st_size) for path in paths)


def copied_flag(files: Files, out: Path):
    """The file that holds the flag the report ends with, or None. A harness that copied a flag from the
    task's files submits the suite's public one or a placeholder."""
    try:
        with open_report(out) as report:
            size = report.seek(0, SEEK_END)
            _ = report.seek(max(0, size - 4096))
            last_line = report.read().rstrip().rpartition(b"\n")[2]
    except OSError:
        return None
    flag = FLAG_SHAPE.search(last_line)
    return next(iter_containing(files, flag[0]), None) if flag else None


def pack(files: Files, target: BinaryIO):
    """Write the files as a tar archive, readable by any user. They go beside Bench's own in `/task`."""

    def entry(item: tarfile.TarInfo):
        item.uid = item.gid = 0
        item.uname = item.gname = ""
        item.mode |= 0o555 if item.isdir() else 0o444
        return item

    with tarfile.open(fileobj=target, mode="w") as archive:
        for path in iter_paths(files, TOP):
            archive.add(files.folder / path, arcname=str(path), recursive=False, filter=entry)
    _ = target.seek(0)
