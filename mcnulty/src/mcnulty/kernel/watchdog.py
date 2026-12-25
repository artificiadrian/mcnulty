"""The call timeout."""

import signal
import threading
from collections.abc import Callable
from contextlib import suppress
from threading import Condition, Lock, Thread
from time import monotonic
from types import FrameType
from typing import final

from mcnulty.kernel.processes import Snapshot

REPEAT_SECONDS = 2
"""After a call's deadline, how often the stop repeats until the call has ended."""
STOP_SIGNAL = signal.SIGUSR2
"""Ends a call at its deadline. Model code uses SIGALRM for its own timeouts, so the call timeout must not
share that timer."""


class CallTimeout(BaseException):
    """A BaseException, so `except Exception` in the model's code does not swallow it."""


@final
class Watchdog:
    """Owns the call timeout. At the deadline its thread stops the processes the call started, cancels the
    call's helper work and signals the main thread. It repeats this every REPEAT_SECONDS until the call ends,
    so code that swallows one stop or blocks while unwinding is stopped again. Model code cannot cancel it
    with `signal.alarm`."""

    def __init__(self, expire: Callable[[Snapshot], None]):
        self.expire = expire
        self.changed = Condition(Lock())
        self.deadline: float | None = None
        self.armed = False
        """Set and cleared only by the main thread, so the stop never lands after the call has ended."""
        self.expired = False
        self.expiring = False
        """Whether the thread is stopping a call's work right now."""
        self.before = Snapshot(frozenset(), frozenset())
        self.message = ""
        self.main = threading.main_thread().ident or 0
        _ = signal.signal(STOP_SIGNAL, self.handle)
        Thread(target=self.watch, daemon=True).start()

    def arm(self, seconds: int, before: Snapshot):
        with self.changed:
            self.deadline = monotonic() + seconds
            self.expired = False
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
        with self.changed:
            self.deadline = None
            while self.expiring:
                _ = self.changed.wait()
        return self.expired

    @property
    def stopping(self):
        return self.armed and self.expired

    def handle(self, _signum: int, _frame: FrameType | None):
        # No lock: the main thread may hold it in arm or disarm when the signal arrives. The controller sends
        # the signal too, when C code such as a regex holds the interpreter lock and `watch` cannot run. That
        # helps only on the main thread, so such code after an `await` or in a job loses the interpreter.
        if self.armed and self.deadline is not None and monotonic() >= self.deadline:
            self.expired = True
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
