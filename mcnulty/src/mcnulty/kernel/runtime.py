"""The interpreter's event loops, its commands and the state of the current call."""

import ast
import asyncio
from collections.abc import Coroutine
from concurrent.futures import Future
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Event, Thread
from time import monotonic
from typing import final

from mcnulty.kernel.jobs import running_loop
from mcnulty.kernel.labels import cut
from mcnulty.kernel.processes import Snapshot, processes, reap, stop_new_children
from mcnulty.kernel.shell import CommandFailed, Result, Shell
from mcnulty.kernel.streams import LINGER_SECONDS, SILENCE, SINK
from mcnulty.kernel.watchdog import CallTimeout, Watchdog

REAP_SECONDS = 1
BEAT_SECONDS = 0.5
SHOWN_PROBLEMS = 3
"""Per kind: incomplete output and failures."""
CALL: ContextVar[int | None] = ContextVar("call", default=None)
"""The number of the call whose coroutine, or a task it started, is running. None in other code."""


def problem_line(cmd: str, result: Result):
    return f"[sh {result.problem}: {cut(cmd)!r}]\n"


@final
@dataclass(slots=True)
class CallState:
    """What belongs to one call and ends with it."""

    number: int
    tree: ast.Module | None = None
    """The call's code, or None when it does not parse."""
    task: asyncio.Task[object] | None = None
    """The call's own coroutine on the model loop, while it runs."""
    pending: set[Future[Result]] = field(default_factory=set)
    """Helper work, cancelled at the deadline."""
    problems: list[tuple[str, Result]] = field(default_factory=list)
    """The commands that failed or whose output is not all they wrote."""
    shown: list[Result] = field(default_factory=list)

    def footer(self):
        """The problems the reply did not show, so a failure never looks like an empty result, nor cut output
        like all of it."""
        unseen = [(cmd, result) for cmd, result in self.problems if not any(result is s for s in self.shown)]
        text = ""
        for kind, incomplete in (("incomplete", True), ("failed", False)):
            lines = [problem_line(cmd, result) for cmd, result in unseen if bool(result.note) is incomplete]
            text += "".join(lines[:SHOWN_PROBLEMS])
            if len(lines) > SHOWN_PROBLEMS:
                text += f"[and {len(lines) - SHOWN_PROBLEMS} more {kind} commands]\n"
        return text


@final
class Runtime:
    """The two event loop threads, the call timeout and the current call."""

    def __init__(self, *, reap_orphans: bool = False):
        self.shell = Shell()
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

    def silence(self):
        """Seconds since the model loop last ran something."""
        return monotonic() - self.beat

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

    def submit(self, work: Coroutine[object, object, Result]) -> Future[Result]:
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

    def ran(self, cmd: str, result: Result, *, check: bool):
        if check and result.returncode:
            raise CommandFailed(cmd, result)
        if not result.problem:
            return result
        if (sink := SINK.get()) is not None:
            with suppress(OSError, ValueError):
                _ = sink[1].write(problem_line(cmd, result).encode("utf-8", "backslashreplace"))
        # A command of a task that an earlier call left is not this call's.
        elif (call := self.call) and CALL.get() in (None, call.number):
            call.problems.append((cmd, result))
        return result

    def run(self, coroutine: Coroutine[object, object, object], call: CallState):
        """Run a call's coroutine on the model loop and wait for it. Interrupted, wait up to LINGER_SECONDS
        for its cleanup, so that what it still starts is there when the timeout stops the call's processes."""
        ended = Event()

        async def within():
            _ = CALL.set(call.number)
            call.task = asyncio.current_task()
            try:
                return await coroutine
            finally:
                call.task = None
                ended.set()

        try:
            return wait_for(asyncio.run_coroutine_threadsafe(within(), self.loop))
        except BaseException:
            if not ended.wait(LINGER_SECONDS) and (task := call.task):
                # A bare `except:` in a loop swallows every cancellation. Its prints would fill the replies of
                # all later calls. Tasks it started have a context of their own and still print.
                _ = self.loop.call_soon_threadsafe(SINK.set, SILENCE, context=task.get_context())
            raise


def spin(loop: asyncio.AbstractEventLoop):
    """Run a loop for the whole task. Model code can stop it, or end it with SystemExit or
    KeyboardInterrupt from a task, which asyncio re-raises out of the loop; it starts again."""
    while not loop.is_closed():
        with suppress(BaseException):
            loop.run_forever()


def wait_for[T](future: Future[T]) -> T:
    """A timeout that interrupts the wait cancels the work at its next await."""
    try:
        return future.result()
    except BaseException:
        _ = future.cancel()
        raise
