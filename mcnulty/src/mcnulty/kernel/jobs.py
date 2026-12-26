"""Background jobs."""

import asyncio
import codecs
from collections.abc import Callable, Coroutine, Generator
from concurrent import futures
from concurrent.futures import Future
from contextlib import suppress
from pathlib import Path
from time import monotonic
from typing import BinaryIO, cast, final, override

from mcnulty.kernel.labels import age, short, size
from mcnulty.kernel.shell import CAPTURE_BYTES, Result, seconds
from mcnulty.kernel.streams import LINGER_SECONDS, SAVED_BYTES, SINK
from mcnulty.kernel.tracebacks import format_error

CHECK_SECONDS = 1
"""Between two looks at the size of a job's output."""


def running_loop():
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


@final
class Job:
    """A `bg` job: a shell command on the helper loop or a coroutine on the model loop, which keeps running
    between calls. Its stdout and stderr go to files in the workspace's bg folder, and each reply reports it
    while it runs and once when it ends."""

    def __init__(
        self,
        number: int,
        label: str,
        directory: Path,
        work: Callable[[tuple[BinaryIO, BinaryIO]], Coroutine[object, object, object]],
        loop: asyncio.AbstractEventLoop,
        *,
        command: bool,
    ):
        directory.mkdir(parents=True, exist_ok=True)
        self.number = number
        self.label = label
        self.command = command
        self.paths = (directory / f"{number:04d}.out", directory / f"{number:04d}.err")
        self.offsets = [0, 0]
        self.decoders = [codecs.getincrementaldecoder("utf-8")(errors="replace") for _ in range(2)]
        self.started = monotonic()
        self.reported = False
        self.logs: tuple[BinaryIO, BinaryIO] = (
            self.paths[0].open("wb", buffering=0),
            self.paths[1].open("wb", buffering=0),
        )
        self.loop = loop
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
        value = self.future.result()
        return f"exit {value}" if self.command else f"returned {short(value)}"

    def result(self):
        """The command's exit status or the coroutine's return value. Re-raises its error. Raises while
        the job runs."""
        if not self.done:
            message = f"job {self.number} is still running; wait for it with wait(job) or check job.done"
            raise RuntimeError(message)
        return self.future.result()

    def cancel(self):
        """Cancel the job at its next await; a command is stopped with its group. Outside async code, wait
        up to LINGER_SECONDS for it to end."""
        task = self.task
        _ = self.future.cancel() if task is None else self.loop.call_soon_threadsafe(task.cancel)
        if running_loop() is None:
            _ = futures.wait([self.future], LINGER_SECONDS)

    # The names of a subprocess.Popen, so habits from there work.
    kill = terminate = cancel

    @property
    def returncode(self):
        """A command's exit status. None while it runs, when it was cancelled and for a coroutine."""
        ended = self.command and self.done and not self.future.cancelled() and not self.future.exception()
        return cast("int", self.future.result()) if ended else None

    def poll(self):
        return self.returncode

    def wait(self, timeout: float | str | None = None):
        """Block until the job ends or `timeout` seconds pass, and return its exit status."""
        limit = seconds(timeout)
        if running_loop() is not None:
            message = "job.wait() would block the event loop, because jobs need it; use `await job`"
            raise RuntimeError(message)
        _ = futures.wait([self.future], limit)
        return self.returncode

    def __await__(self) -> Generator[object, None, object]:
        # Shielded, so a waiter's timeout or cancellation leaves the job running.
        return asyncio.shield(asyncio.wrap_future(self.future)).__await__()

    def read(self):
        """Output written since the last read, up to CAPTURE_BYTES per stream; the rest comes next time."""
        datas: list[bytes] = []
        for index, path in enumerate(self.paths):
            with path.open("rb") as stream:
                _ = stream.seek(self.offsets[index])
                datas.append(stream.read(CAPTURE_BYTES))
        texts = [decoder.decode(data) for decoder, data in zip(self.decoders, datas, strict=True)]
        # Advance only once the text exists, so an interrupted read loses nothing.
        for index, data in enumerate(datas):
            self.offsets[index] += len(data)
        return Result(texts[0], texts[1], self.returncode)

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
