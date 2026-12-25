"""The files a task gives the harness, such as the source code that players of a CTF received."""

import tarfile
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from bench.contract import PROMPT, TASK_JSON


class FilesError(RuntimeError):
    """A task's files would replace Bench's own, or show the harness something outside their folder."""


@dataclass(frozen=True, slots=True)
class Files:
    folder: Path
    without: tuple[str, ...] = ()
    """Globs for the names of files and folders the harness must not see, such as solutions and flags."""


def pack(files: Files, target: BinaryIO):
    """Write the files as a tar archive, readable by any user. They go beside Bench's own in `/task`."""
    root = files.folder.resolve(strict=True)

    def entry(item: tarfile.TarInfo):
        path = PurePosixPath(item.name)
        if any(fnmatchcase(path.name, glob) for glob in files.without):
            return None
        if item.name in (PROMPT, TASK_JSON):
            message = f"the task's {item.name} would replace Bench's"
            raise FilesError(message)
        if item.issym() and not (root / path).resolve().is_relative_to(root):
            message = f"{path} links to a place outside the task's files"
            raise FilesError(message)
        item.uid = item.gid = 0
        item.uname = item.gname = ""
        item.mode |= 0o555 if item.isdir() else 0o444
        return item

    with tarfile.open(fileobj=target, mode="w") as archive:
        for path in sorted(root.iterdir()):
            archive.add(path, arcname=path.name, filter=entry)
    _ = target.seek(0)
