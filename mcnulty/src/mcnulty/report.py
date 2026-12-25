"""The files a run leaves for the caller: the report, which the model usually writes, and the stop reason."""

import os
import secrets
from contextlib import contextmanager, suppress
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from typing import BinaryIO

from mcnulty.model import StopReason


@contextmanager
def workspace_directory(out: Path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root = os.open(out, flags)
    try:
        with suppress(FileExistsError):
            os.mkdir("workspace", dir_fd=root)
        directory = os.open("workspace", flags, dir_fd=root)
    finally:
        os.close(root)
    try:
        yield directory
    finally:
        os.close(directory)


def prepare(out: Path):
    """Create the output folder and its workspace before a run. Refuses links and a report that is already
    there, so from then on a file at the report path is the model's."""
    out.mkdir(parents=True, exist_ok=True)
    with workspace_directory(out) as directory:
        try:
            _ = os.stat("report.md", dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise FileExistsError(out / "workspace/report.md")


def set_aside(directory: int):
    os.rename("report.md", "report.md.model", src_dir_fd=directory, dst_dir_fd=directory)


def keep_plain_report(out: Path):
    """Leave a plain file at the report path and move anything else to report.md.model. A link could
    point outside the folder, and reading a pipe could block."""
    with workspace_directory(out) as directory:
        try:
            entry = os.stat("report.md", dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        if not S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            set_aside(directory)


def open_text(directory: int):
    """The model's report, or None when there is none or it is blank."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        stream = os.fdopen(os.open("report.md", flags, dir_fd=directory), "rb")
    except FileNotFoundError:
        return None
    # The model controls the size, so never hold the whole file in memory.
    while chunk := stream.read(64 * 1024):
        if chunk.strip():
            _ = stream.seek(0)
            return stream
    stream.close()
    set_aside(directory)
    return None


def finish_report(out: Path, reply: bytes) -> BinaryIO:
    """Open the report of a completed run: the model's file, or its reply, saved as the report."""
    keep_plain_report(out)
    with workspace_directory(out) as directory:
        written = open_text(directory)
    if written:
        return written
    save_report(out, reply)
    return BytesIO(reply)


def save_report(out: Path, data: bytes):
    # Publish only a complete file. Linking fails if anything already owns the report name.
    with workspace_directory(out) as directory:
        name = f".report-{secrets.token_hex(16)}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(name, flags, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                _ = stream.write(data)
            os.link(name, "report.md", src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        finally:
            os.unlink(name, dir_fd=directory)


def report_stop(out: Path, reason: StopReason):
    # This optional report must never overwrite a file or change the exit status.
    if out.is_symlink():
        return
    with suppress(OSError), (out / "stop_reason.txt").open("x", encoding="utf-8") as report:
        print(reason, file=report)
