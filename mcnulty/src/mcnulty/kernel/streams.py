"""Where printed text goes: to the current call, to a job's log or nowhere."""

import io
import os
from contextlib import suppress
from contextvars import ContextVar
from select import select
from typing import BinaryIO, cast, final, override

SAVED_BYTES = 1024**3
"""The most output saved for one call or in one file of a job, so endless printing cannot fill the disk."""
LINGER_SECONDS = 1
"""How long `sh` and a call wait for writers that outlive them."""


def write_all(descriptor: int, data: bytes):
    view = memoryview(data)
    while view:
        try:
            view = view[os.write(descriptor, view) :]
        except BlockingIOError:
            # A program that shares the pipe, such as Node.js, can make it non-blocking.
            _ = select([], [descriptor], [])


def report(text: str):
    """Write the kernel's own message to the call's output, whatever the model did to sys.stderr."""
    with suppress(OSError):
        write_all(2, text.encode("utf-8", "backslashreplace"))


SINK: ContextVar[tuple[BinaryIO, BinaryIO] | None] = ContextVar("sink", default=None)
"""A `bg` job's log files, set inside its task. Its prints go there instead of into whichever call is current,
and its commands are spared by call timeouts like the job."""
SILENCE = (io.BytesIO(), io.BytesIO())
"""The sink of a stopped call's coroutine that goes on. Closed, so it loses the text."""
for closed in SILENCE:
    closed.close()


@final
class Router(io.TextIOBase):
    """sys.stdout or sys.stderr. A `bg` task's writes go to its log. All others go to the descriptor, which
    the current call captures, even when a task or thread of an earlier call prints. Native writes to the
    descriptor bypass this."""

    encoding = "utf-8"

    def __init__(self, descriptor: int):
        super().__init__()
        self.descriptor = descriptor
        self.buffer = BinaryRouter(self)

    def send(self, data: bytes):
        sink = SINK.get()
        if sink is not None:
            # A log that is closed or full loses the text, never the task.
            with suppress(OSError, ValueError):
                _ = sink[self.descriptor - 1].write(data)
            return
        write_all(self.descriptor, data)

    @override
    def write(self, s: str, /) -> int:
        self.send(s.encode("utf-8", "backslashreplace"))
        return len(s)

    def reconfigure(self, **_options: object):
        """Scripts often ask for UTF-8 or line buffering. Text is UTF-8 and never buffered here."""

    @override
    def close(self):
        """Scripts close sys.stdout or a wrapper around it. The next call still needs it."""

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
    def close(self):
        """Stays open like Router."""

    @override
    def writable(self):
        return True
