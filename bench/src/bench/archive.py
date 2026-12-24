"""Finished attempts keep their large logs compressed. `open_log` reads either form."""

import os
import shutil
from collections.abc import Iterator
from compression.zstd import ZstdError, ZstdFile
from io import BufferedIOBase
from pathlib import Path

LEVEL = 10
CHUNK = 1024 * 1024
MODEL_LOG = "model.jsonl"
REJECTED_LOG = "model.final.jsonl"
LOGS = ("events.jsonl", MODEL_LOG, REJECTED_LOG)
# Written by or for the harness, which can use the same file names.
HARNESS_FOLDERS = ("out", "task")


class ArchiveError(Exception):
    """A log could not be packed. Its original is still there."""


def packed(log: Path):
    return log.with_name(f"{log.name}.zst")


def locate(log: Path):
    """The file that holds a log. A packed copy is complete once it exists, while a stalled reader can
    still create an empty original beside it."""
    copy = packed(log)
    return copy if is_file(copy) else log


def is_file(path: Path):
    return path.is_file(follow_symlinks=False)


def packable(log: Path):
    """An empty log has nothing to save, and an empty Zstandard file does not read back."""
    return is_file(log) and log.stat().st_size > 0


def open_log(log: Path) -> BufferedIOBase:
    path = locate(log)
    return path.open("rb") if path == log else ZstdFile(path)


def same(first: BufferedIOBase, second: BufferedIOBase):
    while chunk := first.read(CHUNK):
        if second.read(CHUNK) != chunk:
            return False
    return not second.read(1)


def check_copy(log: Path, copy: Path):
    try:
        with log.open("rb") as original, ZstdFile(copy) as unpacked:
            matches = same(original, unpacked)
    except (EOFError, ZstdError) as error:
        message = f"the packed copy of {log.name} is damaged"
        raise ArchiveError(message) from error
    if not matches:
        message = f"{log.name} differs from its packed copy"
        raise ArchiveError(message)


def pack(log: Path):
    """Compress a log. Its original goes only after the packed copy reads back the same."""
    target = packed(log)
    if is_file(target):
        check_copy(log, target)
    else:
        temporary = target.with_suffix(".tmp")
        try:
            with log.open("rb") as source, temporary.open("wb") as file:
                with ZstdFile(file, "wb", level=LEVEL) as stream:
                    shutil.copyfileobj(source, stream, CHUNK)
                file.flush()
                os.fsync(file.fileno())
            check_copy(log, temporary)
            _ = temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    log.unlink()


def pack_attempt(folder: Path):
    """Pack an attempt's logs. A rejected model log that matches the kept one holds nothing new."""
    rejected = folder / REJECTED_LOG
    kept = folder / MODEL_LOG
    if is_file(rejected) and is_file(locate(kept)):
        try:
            with rejected.open("rb") as first, open_log(kept) as second:
                repeated = same(first, second)
        except (EOFError, ZstdError) as error:
            message = f"the packed copy of {kept.name} is damaged"
            raise ArchiveError(message) from error
        if repeated:
            rejected.unlink()
    for name in LOGS:
        if packable(folder / name):
            pack(folder / name)


def iter_unpacked(batch: Path) -> Iterator[Path]:
    """The attempt folders of a batch with a log to pack, including attempts that were replaced."""
    for folder, folders, files in batch.walk():
        folders[:] = sorted(name for name in folders if name not in HARNESS_FOLDERS)
        if any(name in LOGS and packable(folder / name) for name in files):
            yield folder


def log_bytes(folder: Path):
    paths = (path for name in LOGS for path in (folder / name, packed(folder / name)))
    return sum(path.stat().st_size for path in paths if is_file(path))
