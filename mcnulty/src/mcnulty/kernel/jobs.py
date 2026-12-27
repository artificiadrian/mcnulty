"""Background jobs."""

import asyncio
import signal
from abc import ABC, abstractmethod
from collections.abc import Callable, Coroutine, Generator
from concurrent import futures
from concurrent.futures import Future
from contextlib import suppress
from pathlib import Path
from time import monotonic
from typing import BinaryIO, NoReturn, cast, final, override

from mcnulty.kernel.labels import age, short, size
from mcnulty.kernel.shell import CAPTURE_BYTES, Result, decode, replaced, seconds
from mcnulty.kernel.streams import LINGER_SECONDS, SAVED_BYTES, SINK
from mcnulty.kernel.tracebacks import format_error

CHECK_SECONDS = 1
"""Between two looks at the size of a job's output."""
INSTEAD = {
    "output": "job.read() for its output",
    "stdout": "job.read() for its output",
    "stderr": "job.read() for its output",
    "poll": "job.done, because only a command has an exit status",
    "returncode": "job.done, because only a command has an exit status",
}
"""What to use for a name that a job does not have."""


def running_loop():
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


class Job(ABC):
    """A `bg` job, which keeps running between calls. Its stdout and stderr go to files in the workspace's bg
    folder, and each reply reports it while it runs and once when it ends."""

    def __init__(
        self,
        number: int,
        label: str,
        directory: Path,
        work: Callable[[tuple[BinaryIO, BinaryIO]], Coroutine[object, object, object]],
        loop: asyncio.AbstractEventLoop,
    ):
        directory.mkdir(parents=True, exist_ok=True)
        self.number: int = number
        self.label: str = label
        self.paths: tuple[Path, Path] = (directory / f"{number:04d}.out", directory / f"{number:04d}.err")
        self.offsets: list[int] = [0, 0]
        self.behind: bool = False
        """Whether the last read left output waiting, which no reply has said since."""
        self.started: float = monotonic()
        self.reported: bool = False
        self.logs: tuple[BinaryIO, BinaryIO] = (
            self.paths[0].open("wb", buffering=0),
            self.paths[1].open("wb", buffering=0),
        )
        self.loop: asyncio.AbstractEventLoop = loop
        self.task: asyncio.Task[object] | None = None
        self.check: asyncio.TimerHandle | None = None
        self.future: Future[object] = asyncio.run_coroutine_threadsafe(self.run(work(self.logs)), loop)
        self.future.add_done_callback(self.close)

    async def run(self, work: Coroutine[object, object, object]):
        self.task = asyncio.current_task()
        _ = SINK.set(self.logs)
        self.check_size()
        try:
            return await work
        finally:
            if self.check:
                self.check.cancel()

    def check_size(self):
        """Commands write to the files themselves, so only their size shows how much a job prints. A timer,
        because code that waits for `asyncio.all_tasks()` would wait for a task of ours too."""
        if all(log.tell() <= SAVED_BYTES for log in self.logs):
            self.check = self.loop.call_later(CHECK_SECONDS, self.check_size)
            return
        _ = self.logs[1].write(b"\nStopped, because the job printed more than its files may hold.\n")
        if self.task:
            _ = self.task.cancel()

    def close(self, future: Future[object]):
        if not future.cancelled() and (error := future.exception()) is not None:
            with suppress(OSError, ValueError):
                _ = self.logs[1].write(format_error(error).encode("utf-8", "backslashreplace"))
        for log in self.logs:
            with suppress(OSError):
                log.close()

    @property
    def done(self):
        return self.future.done()

    @property
    def crashed(self):
        """Whether it ended with an error of its own."""
        return self.done and not self.future.cancelled() and self.future.exception() is not None

    @property
    def failed(self):
        return self.crashed

    @abstractmethod
    def outcome(self, value: object) -> str:
        """The status of a job that ended with `value`."""

    def exit_status(self) -> int | None:
        """Of a job that is done. None for a job that has none."""
        return None

    def status(self):
        """How it ended, such as `exit 0` or `failed: ValueError: x`. Only called when done."""
        if self.future.cancelled():
            return "cancelled"
        error = self.future.exception()
        if error is not None:
            try:
                return f"failed: {type(error).__name__}: {error}"[:120]
            except Exception:  # A model's error may fail to print, and the reply must not.
                return f"failed: {type(error).__name__}"
        return self.outcome(self.future.result())

    def result(self):
        """The command's exit status or the coroutine's return value. Re-raises its error. Raises while
        the job runs and when it was cancelled."""
        if not self.done:
            message = f"job {self.number} is still running; wait for it with wait(job) or check job.done"
            raise RuntimeError(message)
        if self.future.cancelled():
            raise self.cancellation()
        return self.future.result()

    def cancellation(self):
        return futures.CancelledError(f"job {self.number} was cancelled")

    def cancel(self):
        """Cancel the job at its next await; a command is stopped with its group. Outside async code, wait
        up to LINGER_SECONDS for it to end."""
        task = self.task
        _ = self.future.cancel() if task is None else self.loop.call_soon_threadsafe(task.cancel)
        if running_loop() is None:
            _ = futures.wait([self.future], LINGER_SECONDS)

    # The names of a subprocess.Popen, so habits from there work.
    def kill(self):
        self.cancel()

    def terminate(self):
        self.cancel()

    def __getattr__(self, name: str) -> NoReturn:
        instead = f"; use {INSTEAD[name]}" if name in INSTEAD else ""
        message = f"{type(self).__name__!r} object has no attribute {name!r}{instead}"
        raise AttributeError(message)

    def block(self, timeout: float | str | None):
        """Wait until the job ends or `timeout` seconds pass."""
        limit = seconds(timeout)
        if running_loop() is not None:
            message = "job.wait() would block the event loop, because jobs need it; use `await job`"
            raise RuntimeError(message)
        _ = futures.wait([self.future], limit)

    async def end(self):
        ending = asyncio.wrap_future(self.future)
        try:
            # Shielded, so a waiter's timeout or cancellation leaves the job running.
            return await asyncio.shield(ending)
        except asyncio.CancelledError:
            if ending.cancelled():
                # Passed on as it is, it would look like a cancellation of the waiter.
                raise self.cancellation() from None
            raise

    def __await__(self) -> Generator[object, None, object]:
        return self.end().__await__()

    def read(self):
        """Output written since the last read, up to CAPTURE_BYTES per stream; the rest comes next time, and
        the note says so."""
        # Asked first, so the output of a job that is done is all there.
        done = self.done
        datas: list[bytes] = []
        for index, path in enumerate(self.paths):
            with path.open("rb") as stream:
                _ = stream.seek(self.offsets[index])
                datas.append(stream.read(CAPTURE_BYTES))
        full = [len(data) == CAPTURE_BYTES for data in datas]
        # A character whose end is not written yet stays for the next read.
        streams = [decode(data, final=done and not more) for data, more in zip(datas, full, strict=True)]
        # Advance only once the text exists, so an interrupted read loses nothing.
        for index, stream in enumerate(streams):
            self.offsets[index] += stream.used
        waiting = self.unread() if any(full) else 0
        self.behind = waiting > 0
        ended = self.status() if done else ""
        notes = [ended] if self.crashed or (done and self.future.cancelled()) else []
        if waiting:
            notes.append(f"{size(waiting)} more to read; call read() again")
        notes.extend(replaced(streams, f"the exact bytes are in {self.paths[0]} and .err"))
        returncode = self.exit_status() if done and not self.crashed else None
        return Result(streams[0].text, streams[1].text, returncode, "; ".join(notes), ended)

    def unread(self):
        total = 0
        for path, offset in zip(self.paths, self.offsets, strict=True):
            with suppress(OSError):
                total += max(0, path.stat().st_size - offset)
        return total

    def summary(self, done: bool):
        state = self.status() if done else f"running for {age(monotonic() - self.started)}"
        unread = self.unread()
        return f"{self.number} {self.label} {state}" + (f", {size(unread)} unread" if unread else "")

    @override
    def __repr__(self):
        return f"<job {self.summary(self.done)}; output in {self.paths[0]} and .err>"


@final
class CommandJob(Job):
    """A shell command, on the helper loop."""

    @override
    def outcome(self, value: object):
        return f"exit {value}"

    @override
    def exit_status(self):
        return -signal.SIGKILL if self.future.cancelled() else cast("int", self.future.result())

    @property
    @override
    def failed(self):
        return self.crashed or (self.done and not self.future.cancelled() and self.exit_status() != 0)

    @property
    def returncode(self):
        """The exit status, negative for a signal as in subprocess, also when it was cancelled. None while the
        command runs. Raises when it could not start."""
        return self.exit_status() if self.done else None

    def poll(self):
        return self.returncode

    def wait(self, timeout: float | str | None = None):
        """Block until the command ends or `timeout` seconds pass, and return its exit status, or None while
        it still runs."""
        self.block(timeout)
        return self.returncode


@final
class CoroutineJob(Job):
    """A coroutine, on the model loop."""

    @override
    def outcome(self, value: object):
        return f"returned {short(value)}"

    def wait(self, timeout: float | str | None = None):
        """Block until the coroutine ends, and return its value or raise its error, as `result` does. Raises
        TimeoutError when it still runs after `timeout` seconds."""
        self.block(timeout)
        if not self.done:
            message = f"job {self.number} still runs after {timeout} seconds; wait again or check job.done"
            raise TimeoutError(message)
        return self.result()
