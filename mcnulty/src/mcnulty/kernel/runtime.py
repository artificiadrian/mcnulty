"""The interpreter's long-lived state and the helpers built on it."""

import ast
import asyncio
import inspect
from collections.abc import Coroutine
from concurrent import futures
from concurrent.futures import Future
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from itertools import count
from pathlib import Path
from threading import Thread
from time import monotonic
from typing import cast, final

from mcnulty.kernel.jobs import Job, running_loop
from mcnulty.kernel.labels import cut, newest
from mcnulty.kernel.parsing import as_json, find_forms, find_links
from mcnulty.kernel.processes import Snapshot, processes, reap, stop_new_children
from mcnulty.kernel.shell import Result, Shell, checked
from mcnulty.kernel.streams import SINK
from mcnulty.kernel.watchdog import CallTimeout, Watchdog

REAP_SECONDS = 1
BEAT_SECONDS = 0.5
LAG_SECONDS = 2
"""A loop silent this long is blocked by code that does not await, and the reply says so."""
SHOWN_FAILURES = 3
CALL: ContextVar[int | None] = ContextVar("call", default=None)
"""The number of the call whose coroutine, or a task it started, is running. None in other code."""


@final
@dataclass(slots=True)
class CallState:
    """What belongs to one call and ends with it."""

    number: int
    tree: ast.Module | None = None
    """The call's code, or None when it does not parse."""
    task: asyncio.Task[object] | None = None
    """The call's own coroutine on the model loop, while it runs."""
    pending: set[Future[object]] = field(default_factory=set)
    """Helper work, cancelled at the deadline."""
    failures: list[tuple[str, Result]] = field(default_factory=list)
    shown: list[Result] = field(default_factory=list)

    def footer(self):
        """The failed commands the reply did not show, so a failure never looks like an empty result."""
        unseen = [(cmd, result) for cmd, result in self.failures if not any(result is s for s in self.shown)]
        lines = [f"[sh {result.problem}: {cut(cmd)!r}]" for cmd, result in unseen[:SHOWN_FAILURES]]
        if len(unseen) > SHOWN_FAILURES:
            lines.append(f"[and {len(unseen) - SHOWN_FAILURES} more failed commands]")
        return "".join(f"{line}\n" for line in lines)


@final
class Runtime:
    """The interpreter's long-lived state: the two event loop threads, the call timeout, the jobs and the
    helpers."""

    def __init__(self, origin: Path, *, reap_orphans: bool = False):
        self.origin = origin
        self.shell = Shell()
        self.jobs: list[Job] = []
        self.numbers = count(1)
        self.call: CallState | None = None
        """The current call, or None between calls."""
        self.start_loops()
        self.beat = monotonic()
        self.watchdog = Watchdog(self.expire)
        _ = self.loop.call_soon_threadsafe(self.heartbeat)
        if reap_orphans:
            _ = self.helper_loop.call_soon_threadsafe(self.reaper)

    def start_loops(self):
        """Also called in a forked worker process, which has a copy of the loops but not their threads."""
        self.loop = asyncio.new_event_loop()
        """The model loop: top-level await and `bg` tasks."""
        self.helper_loop = asyncio.new_event_loop()
        """Commands. Model code never runs here."""
        for loop in (self.loop, self.helper_loop):
            Thread(target=spin, args=(loop,), daemon=True).start()

    def heartbeat(self):
        self.beat = monotonic()
        _ = self.loop.call_later(BEAT_SECONDS, self.heartbeat)

    def reaper(self):
        with suppress(Exception):
            table = processes()
            reap(table)
            self.shell.forget_ended(table)
        _ = self.helper_loop.call_later(REAP_SECONDS, self.reaper)

    def expire(self, before: Snapshot):
        try:
            stop_new_children(before, self.shell.job_groups)
        finally:
            for future in list(call.pending) if (call := self.call) else ():
                _ = future.cancel()

    def on_model_loop(self):
        return running_loop() is self.loop

    def submit(self, work: Coroutine[object, object, object]) -> Future[object]:
        """Run helper work on the helper loop. Work outside `bg` jobs belongs to the call: after the deadline
        it is refused, and at the deadline it is cancelled."""
        if SINK.get() is not None:
            return asyncio.run_coroutine_threadsafe(work, self.helper_loop)
        if self.watchdog.stopping:
            work.close()
            raise CallTimeout(self.watchdog.message)
        future = asyncio.run_coroutine_threadsafe(work, self.helper_loop)
        if call := self.call:
            call.pending.add(future)
            future.add_done_callback(call.pending.discard)
        return future

    def ran(self, cmd: str, result: Result):
        # A command of a job, or of a task that an earlier call left, is not this call's.
        call = self.call if SINK.get() is None else None
        if result.returncode and call and CALL.get() in (None, call.number):
            call.failures.append((cmd, result))
        return result

    def helpers(self) -> dict[str, object]:
        def sh(cmd: str, timeout: float | None = None) -> Result:
            """Run `cmd` with a fresh bash in the interpreter's current directory and environment, and return
            its stdout, stderr and exit status. A command still running after `timeout` seconds is stopped
            with every process in its group; the call goes on."""
            work = self.shell.run(checked(cmd), timeout, SINK.get() is not None)
            own = call.task if (call := self.call) else None
            if self.on_model_loop() and asyncio.current_task() is not own:
                work.close()
                message = "sh() would block the event loop in this task; use `await ash(cmd)`"
                raise RuntimeError(message)
            return self.ran(cmd, cast("Result", wait_for(self.submit(work))))

        async def ash(cmd: str, timeout: float | None = None) -> Result:
            """`sh` for async code: `await ash(cmd)`."""
            work = self.shell.run(checked(cmd), timeout, SINK.get() is not None)
            return self.ran(cmd, cast("Result", await asyncio.wrap_future(self.submit(work))))

        sh.__qualname__ = "sh"
        ash.__qualname__ = "ash"
        return {
            "sh": sh,
            "ash": ash,
            "bg": self.bg,
            "wait": self.wait,
            "as_json": as_json,
            "find_links": find_links,
            "find_forms": find_forms,
        }

    def bg(self, target: str | Coroutine[object, object, object]):
        """Start a shell command or a coroutine that keeps running after the call, and return its job."""
        directory = self.origin / "bg"
        if isinstance(target, str):
            job = Job(
                next(self.numbers),
                repr(cut(target)),
                directory,
                partial(self.shell.detached, target),
                self.helper_loop,
                command=True,
            )
        elif inspect.iscoroutine(target):
            coroutine = cast("Coroutine[object, object, object]", target)
            job = Job(
                next(self.numbers),
                f"{coroutine.__qualname__}()",
                directory,
                lambda _logs: coroutine,
                self.loop,
                command=False,
            )
        else:
            hint = " Call it: bg(work())." if callable(target) else ""
            message = f"bg takes a shell command or a coroutine, not {type(target).__name__}.{hint}"
            raise TypeError(message)
        self.jobs.append(job)
        return job

    def wait(self, *jobs: Job, timeout: float | None = None, first: bool = False):
        """Block until the jobs finish, or the first of them with `first`, or `timeout` seconds pass.
        Without jobs, wait for every running job. Each reply reports the jobs that finished."""
        if self.on_model_loop():
            message = "wait() cannot run on the event loop, because jobs need it; use `await job`"
            raise RuntimeError(message)
        targets = jobs or tuple(job for job in self.jobs if not job.done)
        when = futures.FIRST_COMPLETED if first else futures.ALL_COMPLETED
        _ = futures.wait([job.future for job in targets], timeout, when)

    def notes(self):
        """The jobs line: each running job, and each finished one once. Names a blocked loop."""
        parts: list[str] = []
        for job in list(self.jobs):
            done = job.done
            if not done or not job.reported:
                parts.append(job.summary(done))
                job.reported = done
        blocked = monotonic() - self.beat
        if blocked > LAG_SECONDS:
            parts.append(f"the event loop has been blocked for {blocked:.0f} s by code that does not await")
        return "; ".join(newest(parts))

    def run(self, coroutine: Coroutine[object, object, object], call: CallState):
        """Run a call's coroutine on the model loop and wait for it."""

        async def within():
            _ = CALL.set(call.number)
            call.task = asyncio.current_task()
            try:
                return await coroutine
            finally:
                call.task = None

        return wait_for(asyncio.run_coroutine_threadsafe(within(), self.loop))

    def close(self):
        for job in self.jobs:
            job.cancel()


def spin(loop: asyncio.AbstractEventLoop):
    """Run a loop for the whole task. Model code can stop it, or end it with SystemExit or
    KeyboardInterrupt from a task, which asyncio re-raises out of the loop; it starts again."""
    while not loop.is_closed():
        with suppress(BaseException):
            loop.run_forever()


def wait_for(future: Future[object]):
    """A timeout that interrupts the wait cancels the work at its next await."""
    try:
        return future.result()
    except BaseException:
        _ = future.cancel()
        raise
