"""Where printed text goes: to the current call, to a job's log or nowhere."""

import io
import os
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar
from typing import BinaryIO, cast, final, override

SAVED_BYTES = 1024**3
"""The most output saved for one call or in one file of a job, so endless printing cannot fill the disk."""
LINGER_SECONDS = 1
"""How long `sh` and a call wait for writers that outlive them."""


def write_all(descriptor: int, data: bytes):
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view) :]


def report(text: str):
    """Write the kernel's own message to the call's output, whatever the model did to sys.stderr."""
    with suppress(OSError):
        write_all(2, text.encode("utf-8", "backslashreplace"))


SINK: ContextVar[tuple[BinaryIO, BinaryIO] | None] = ContextVar("sink", default=None)
"""A `bg` job's log files, set inside its task. Its prints go there instead of into whichever call is current,
and its commands are spared by call timeouts like the job."""
CALL: ContextVar[int | None] = ContextVar("call", default=None)
"""The number of the call whose coroutine, or a task it started, is running. None outside calls."""


@final
class Router(io.TextIOBase):
    """sys.stdout or sys.stderr. A `bg` task's writes go to its log. Writes from the coroutine of a call
    that has ended are dropped, so a timed-out call cannot print into later ones. All others go to the
    descriptor, which the current call captures. Native writes to the descriptor bypass this."""

    encoding = "utf-8"

    def __init__(self, descriptor: int, current: Callable[[], int | None]):
        super().__init__()
        self.descriptor = descriptor
        self.current = current
        self.buffer = BinaryRouter(self)

    def send(self, data: bytes):
        sink = SINK.get()
        if sink is not None:
            # A log that is closed or full loses the text, never the task.
            with suppress(OSError, ValueError):
                _ = sink[self.descriptor - 1].write(data)
            return
        owner = CALL.get()
        if owner is None or owner == self.current():
            write_all(self.descriptor, data)

    @override
    def write(self, s: str, /) -> int:
        self.send(s.encode("utf-8", "backslashreplace"))
        return len(s)

    def reconfigure(self, **_options: object):
        """Scripts often ask for UTF-8 or line buffering. Text is UTF-8 and never buffered here."""

    @override
    def fileno(self):
        return self.descriptor

    @override
    def writable(self):
        return True


@final
class BinaryRouter(io.RawIOBase):
    """`sys.stdout.buffer`: bytes routed like text."""

    def __init__(self, text: Router):
        super().__init__()
        self.text = text

    @override
    def write(self, b: object, /) -> int:
        data = bytes(cast("bytes", b))
        self.text.send(data)
        return len(data)

    @override
    def writable(self):
        return True
