"""The files McNulty itself writes for the caller: the report and the stop reason."""

import os
import secrets
from contextlib import contextmanager, suppress
from enum import StrEnum
from pathlib import Path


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


def check_report_path(out: Path):
    with workspace_directory(out) as directory:
        try:
            _ = os.stat("report.md", dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise FileExistsError(out / "workspace/report.md")


def move_model_report(out: Path):
    """Move a file or link the model left at the report path to report.md.model, so the path holds only
    the controller's report."""
    with workspace_directory(out) as directory, suppress(FileNotFoundError):
        os.rename("report.md", "report.md.model", src_dir_fd=directory, dst_dir_fd=directory)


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


def report_stop(out: Path, reason: StrEnum):
    # This optional report must never overwrite a file or change the exit status.
    if out.is_symlink():
        return
    with suppress(OSError), (out / "stop_reason.txt").open("x", encoding="utf-8") as report:
        print(reason, file=report)
