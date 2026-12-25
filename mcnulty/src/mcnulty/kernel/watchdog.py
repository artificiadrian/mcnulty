"""The call timeout."""

import signal
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
from threading import Condition, Lock, Thread, get_ident
from time import monotonic
from types import CodeType, FrameType
from typing import final

from mcnulty.kernel.processes import Snapshot

REPEAT_SECONDS = 2
"""After a call's deadline, how often the stop repeats until the call has ended."""
STOP_SIGNAL = signal.SIGUSR2
"""Ends a call at its deadline. Model code uses SIGALRM for its own timeouts, so the call timeout must not
share that timer."""
MONITOR = sys.monitoring
MONITOR_ID = 4
"""One of Python's six IDs for tools that watch running code. Debuggers and profilers use others."""


class CallTimeout(BaseException):
    """A BaseException, so `except Exception` in the model's code does not swallow it."""


@final
class Watchdog:
    """Owns the call timeout. At the deadline its thread stops the processes the call started, cancels the
    call's helper work and signals the main thread. It repeats this every REPEAT_SECONDS until the call ends,
    so code that swallows one stop or blocks while unwinding is stopped again. Model code cannot cancel it
    with `signal.alarm`.

    A bare `except:` in a loop would swallow every stop, because each lands inside its `try`. So each stop
    after the first is raised again at the next lines of the model's code, which are in that handler. The
    second stop does so once and each later one once more, for handlers around handlers."""

    def __init__(self, expire: Callable[[Snapshot], None]):
        self.expire = expire
        self.changed = Condition(Lock())
        self.deadline: float | None = None
        self.armed = False
        """Set and cleared only by the main thread, so the stop never lands after the call has ended."""
        self.expired = False
        self.expiring = False
        """Whether the thread is stopping a call's work right now."""
        self.stops = 0
        """How often the call was stopped."""
        self.repeats = 0
        """At how many more lines the latest stop is raised again."""
        self.watched: set[CodeType] = set()
        """The code whose lines are watched for that."""
        self.before = Snapshot(frozenset(), frozenset())
        self.message = ""
        self.main = threading.main_thread().ident or 0
        _ = signal.signal(STOP_SIGNAL, self.handle)
        MONITOR.use_tool_id(MONITOR_ID, "mcnulty")
        _ = MONITOR.register_callback(MONITOR_ID, MONITOR.events.LINE, self.at_line)
        Thread(target=self.watch, daemon=True).start()

    def arm(self, seconds: int, before: Snapshot):
        with self.changed:
            self.deadline = monotonic() + seconds
            self.expired = False
            self.stops = 0
            self.before = before
            self.message = (
                f"The call was stopped after {seconds} seconds. Earlier assignments are kept. "
                "Processes started by this call were stopped, except bg jobs.\n"
            )
            self.changed.notify()
        self.armed = True

    def disarm(self):
        """End the call's watch and return whether it reached its deadline. The call may end on its own
        once its children are stopped, before the stop reaches it, so the caller reports the timeout from
        this. Waits for a stop in progress, which would otherwise hit the next call's work. Raises
        CallTimeout when a stop lands before `armed` is cleared; the second try then succeeds."""
        self.armed = False
        while self.watched:
            MONITOR.set_local_events(MONITOR_ID, self.watched.pop(), MONITOR.events.NO_EVENTS)
        with self.changed:
            self.deadline = None
            while self.expiring:
                _ = self.changed.wait()
        return self.expired

    @property
    def stopping(self):
        return self.armed and self.expired

    def handle(self, _signum: int, frame: FrameType | None):
        # No lock: the main thread may hold it in arm or disarm when the signal arrives. The controller sends
        # the signal too, when C code such as a regex holds the interpreter lock and `watch` cannot run. That
        # helps only on the main thread, so such code after an `await` or in a job loses the interpreter.
        if self.armed and self.deadline is not None and monotonic() >= self.deadline:
            self.expired = True
            self.repeats = self.stops
            self.stops += 1
            while self.repeats and frame:
                if frame.f_code.co_filename == "<call>":
                    self.watched.add(frame.f_code)
                    MONITOR.set_local_events(MONITOR_ID, frame.f_code, MONITOR.events.LINE)
                frame = frame.f_back
            raise CallTimeout(self.message)

    def at_line(self, _code: CodeType, _line: int):
        # A job on another thread may run the same function.
        if self.repeats and self.stopping and get_ident() == self.main:
            self.repeats -= 1
            raise CallTimeout(self.message)

    def watch(self):
        with self.changed:
            while True:
                deadline = self.deadline
                if deadline is None:
                    _ = self.changed.wait()
                    continue
                left = deadline - monotonic()
                if left > 0:
                    _ = self.changed.wait(left)
                    continue
                self.expired = self.expiring = True
                self.changed.release()
                try:
                    # Stop children first, so threads blocked on them return and the call can end. Whatever
                    # fails here, such as a scan without free descriptors, the signal must follow.
                    with suppress(Exception):
                        self.expire(self.before)
                finally:
                    _ = self.changed.acquire()
                    self.expiring = False
                    self.changed.notify()
                if self.deadline is not None:
                    signal.pthread_kill(self.main, STOP_SIGNAL)
                    _ = self.changed.wait(REPEAT_SECONDS)
