"""The files a run leaves for the caller: the report, which the model usually writes, and the stop reason."""

import os
import secrets
from contextlib import suppress
from errno import EACCES, EEXIST, ENOTDIR
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from typing import BinaryIO

from mcnulty.model import StopReason


def workspace_of(out: Path):
    """The run's workspace. Refuses a link, which could lead outside the output folder."""
    workspace = out / "workspace"
    for folder in (out, workspace):
        if folder.is_symlink():
            raise NotADirectoryError(ENOTDIR, "is a link", str(folder))
    return workspace


def prepare(out: Path):
    """Create the output folder and its workspace before a run. Refuses links, folders it cannot write to, and
    a report or trace that is already there, so from then on a file at the report path is the model's."""
    workspace = workspace_of(out)
    workspace.mkdir(parents=True, exist_ok=True)
    for folder in (out, workspace):
        if not os.access(folder, os.W_OK):
            raise PermissionError(EACCES, "not writable", str(folder))
    for file in (workspace / "report.md", out / "trace.jsonl"):
        if file.exists(follow_symlinks=False):
            raise FileExistsError(EEXIST, "already exists", str(file))


def set_aside(report: Path):
    _ = report.rename(report.with_name("report.md.model"))


def keep_plain_report(out: Path):
    """Leave a plain file at the report path, move anything else to report.md.model and return the path. A
    link could point outside the folder, and reading a pipe could block."""
    report = workspace_of(out) / "report.md"
    with suppress(FileNotFoundError):
        entry = report.lstat()
        if not S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            set_aside(report)
    return report


def open_text(report: Path):
    """The model's report, or None when there is none or it is blank."""
    try:
        # The model's processes still run and can replace the file, so opening it must not follow or block.
        stream = os.fdopen(os.open(report, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    except FileNotFoundError:
        return None
    # The model controls the size, so never hold the whole file in memory.
    while chunk := stream.read(64 * 1024):
        if chunk.strip():
            _ = stream.seek(0)
            return stream
    stream.close()
    set_aside(report)
    return None


def finish_report(out: Path, reply: bytes) -> BinaryIO:
    """Open the report of a completed run: the model's file, or its reply, saved as the report."""
    report = keep_plain_report(out)
    if written := open_text(report):
        return written
    save_report(report, reply)
    return BytesIO(reply)


def save_report(report: Path, data: bytes):
    # Publish only a complete file. Linking fails if anything already owns the report name.
    report.parent.mkdir(exist_ok=True)
    temporary = report.with_name(f".report-{secrets.token_hex(16)}")
    try:
        _ = temporary.write_bytes(data)
        report.hardlink_to(temporary)
    finally:
        temporary.unlink(missing_ok=True)


def report_stop(out: Path, reason: StopReason):
    # This optional report must never overwrite a file or change the exit status.
    if out.is_symlink():
        return
    with suppress(OSError), (out / "stop_reason.txt").open("x", encoding="utf-8") as report:
        print(reason, file=report)
