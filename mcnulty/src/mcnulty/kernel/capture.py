"""Captures the output of one call: the start and end for the reply, all of it for the call's file."""

import os
import subprocess
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from io import FileIO
from pathlib import Path
from stat import S_ISREG
from threading import Lock, Thread
from typing import final

from mcnulty.kernel.processes import snapshot
from mcnulty.kernel.streams import LINGER_SECONDS, SAVED_BYTES, report
from mcnulty.kernel.watchdog import CallTimeout, Watchdog

HEAD_BYTES = 4 * 1024
TAIL_BYTES = 4 * 1024
OUTPUT_BYTES = HEAD_BYTES + TAIL_BYTES
"""A reply keeps a call's whole output up to this size, and otherwise its first and last bytes."""


def call_file(root: Path, number: int):
    """Where a call's full output is saved. The worker names it in replies and the prompt describes it."""
    return root / "calls" / f"{number:04d}.out"


def text(data: bytes):
    # NUL reaches providers as is, and some reject it.
    return data.decode(errors="replace").replace("\x00", "\ufffd")


def save_code(path: Path, code: str):
    """Keep a call's code beside its output, so the model can open it once its context was shortened."""
    with suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(code, encoding="utf-8")


def open_transcript(path: Path):
    """The call's output file, or None when it cannot be written, such as on a full disk. Saving is best
    effort: the call runs either way."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return path.open("wb", buffering=0)
    except OSError:
        return None


class Saved(StrEnum):
    """What the call's file holds."""

    ALL = "all"
    START = "start"
    """The first SAVED_BYTES."""
    PART = "part"
    """What fit until a write failed, or nothing."""


@dataclass(frozen=True, slots=True)
class Captured:
    status: int
    head: bytes
    tail: bytes
    cut: int
    """Bytes left out between head and tail."""
    saved: Saved


def read_transcript(path: Path):
    """What a call's file holds, for a call that sent no reply. Model code may have put a link or a pipe
    there, which could lead to the controller's secrets or block, so only a plain file is read."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            entry = os.fstat(descriptor)
            size = entry.st_size if S_ISREG(entry.st_mode) else 0
            if size <= OUTPUT_BYTES:
                return Captured(1, stream.read(size), b"", 0, Saved.PART)
            head = stream.read(HEAD_BYTES)
            _ = stream.seek(size - TAIL_BYTES)
            return Captured(1, head, stream.read(TAIL_BYTES), size - OUTPUT_BYTES, Saved.PART)
    except OSError:
        return Captured(1, b"", b"", 0, Saved.PART)


def unstarted(error: BaseException):
    text = (
        f"The call could not start: {error}. The machine's process or file limit may be full; "
        "stop processes you no longer need.\n"
    )
    return Captured(1, text.encode(), b"", 0, Saved.PART)


@final
class Recording:
    """The output of one call. A thread fills it from a pipe until `finish`; later output is drained and
    dropped."""

    def __init__(self, sink: FileIO | None):
        self.sink = sink
        """The call's file, or None once it cannot be written."""
        self.lock = Lock()
        self.head = bytearray()
        """The first OUTPUT_BYTES, which is everything when nothing is cut."""
        self.tail = bytearray()
        self.total = 0
        self.saved = Saved.PART if sink is None else Saved.ALL
        self.finished = False

    def add(self, chunk: bytes):
        """Returns whether the chunk still belongs to the call."""
        with self.lock:
            if self.finished:
                return False
            self.total += len(chunk)
            self.head.extend(chunk[: max(OUTPUT_BYTES - len(self.head), 0)])
            self.tail.extend(chunk[-TAIL_BYTES:])
            del self.tail[:-TAIL_BYTES]
            return True

    def drain(self, reader: int):
        while chunk := os.read(reader, 65536):
            if not self.add(chunk) or self.sink is None:
                continue
            if self.total > SAVED_BYTES:
                self.saved = Saved.START
                self.close()
                continue
            try:
                _ = self.sink.write(chunk)
            except OSError:
                self.saved = Saved.PART
                self.close()
        self.close()
        os.close(reader)

    def close(self):
        if self.sink is not None:
            with suppress(OSError):
                self.sink.close()
            self.sink = None

    def finish(self, status: int):
        with self.lock:
            self.finished = True
            if self.total <= OUTPUT_BYTES:
                return Captured(status, bytes(self.head), b"", 0, self.saved)
            cut = self.total - HEAD_BYTES - TAIL_BYTES
            return Captured(status, bytes(self.head[:HEAD_BYTES]), bytes(self.tail), cut, self.saved)


def capture(run: Callable[[], int], seconds: int, transcript: Path, watchdog: Watchdog, null: int):
    """Run one call, capturing its combined output and stopping it after `seconds`. `run` returns the exit
    status."""
    try:
        before = snapshot()
        reader, writer = os.pipe()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return unstarted(error)
    # Opened before the model's code runs, so the code finds its file and may move or delete the folder.
    recording = Recording(open_transcript(transcript))
    thread = Thread(target=recording.drain, args=(reader,), daemon=True)
    try:
        thread.start()
    except RuntimeError as error:
        recording.close()
        os.close(reader)
        os.close(writer)
        return unstarted(error)
    # Redirect the descriptors so child processes and native writes are captured too.
    _ = os.dup2(writer, 1)
    _ = os.dup2(writer, 2)
    os.close(writer)
    status = 1
    watchdog.arm(seconds, before)
    try:
        try:
            try:
                status = run()
            finally:
                expired = watchdog.disarm()
        except CallTimeout:
            # Caught only here, so a stop that lands outside the model's code is caught too, even in disarm.
            expired = watchdog.disarm()
        if expired:
            # While it ended, the code may have started a process that no stop saw.
            with suppress(Exception):
                watchdog.expire(before)
            report(watchdog.message)
            status = 1
    finally:
        _ = os.dup2(null, 1)
        _ = os.dup2(null, 2)
        # A process left running, such as a browser, holds the pipe open, so the end never comes.
        thread.join(LINGER_SECONDS)
    return recording.finish(status)
