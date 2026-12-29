"""Run as the controller's child process on the machine's own Python, so it uses only the standard library.

Its argument is the highest job number of an earlier interpreter. An empty line on stdout says that it is
ready. Each request then arrives on stdin as one line: the call's number, its time limit in seconds and the
base64 code, with spaces between them. Each reply leaves on stdout as one JSON line: the call's number and
exit status, the start and end of its output with the number of bytes cut between them, the names a call
that failed had saved, all names the namespace holds, a reminder when the call rebuilt something that
exists, the state of background jobs and the highest job number. Every call's code and full output are kept
in files under the starting directory.

Two asyncio event loops run on their own threads for the whole task. The model loop runs top-level `await`
and `bg` tasks, which keep running between calls. The helper loop runs every command, from `sh`, `ash` and
`bg`; model code never runs on it, so a task that blocks the model loop cannot stall them. The helpers are
builtins, so a model's own name only shadows one and `del` brings it back.

Model code can replace almost anything in this process, so the kernel binds what it needs before any model
code runs and writes its own messages straight to the descriptors.
"""

import base64
import builtins
import json
import multiprocessing
import os
import signal
import sys
from contextlib import contextmanager, suppress
from functools import partial
from pathlib import Path
from types import FrameType, ModuleType

from mcnulty.kernel.background import Jobs
from mcnulty.kernel.capture import call_file, capture, save_code, text
from mcnulty.kernel.execution import execute
from mcnulty.kernel.helpers import helpers
from mcnulty.kernel.linux import prepare_linux
from mcnulty.kernel.names import Names
from mcnulty.kernel.reminders import Reminders
from mcnulty.kernel.runtime import CallState, Runtime
from mcnulty.kernel.streams import Router

PROTOCOL_DESCRIPTORS = 200
"""The kernel's own descriptors start here, above the range that `closerange` recipes sweep."""
ENCODE = json.JSONEncoder(ensure_ascii=False).encode


@contextmanager
def out_of_reach():
    """Hold every free descriptor below PROTOCOL_DESCRIPTORS, so what the kernel opens meanwhile, such as
    its pipes and the event loops' selectors, lands above the range that model code closes with recipes
    such as `os.closerange(3, 200)`. A low descriptor limit leaves the rest below."""
    held: list[int] = []
    with suppress(OSError):
        while (descriptor := os.open(os.devnull, os.O_RDONLY)) < PROTOCOL_DESCRIPTORS:
            held.append(descriptor)
        os.close(descriptor)
    try:
        yield
    finally:
        for descriptor in held:
            os.close(descriptor)


def ignore(_signum: int, _frame: FrameType | None):
    """A handler that does nothing. Unlike SIG_IGN, exec resets it, so commands still get the signal."""


def prepare_workers(runtime: Runtime, pipes: list[int]):
    """Make each process that model code forks one that can be stopped and can use the helpers. `pipes` are
    the descriptors that lead to the controller."""

    def in_worker():
        for number in (signal.SIGTERM, signal.SIGHUP):
            _ = signal.signal(number, signal.SIG_DFL)
        _ = signal.signal(signal.SIGINT, signal.default_int_handler)
        # The controller sees the kernel's end by these pipes closing. Closing the files could wait for a
        # lock that a thread of the kernel held. A worker that forks again has none left to close.
        while pipes:
            os.close(pipes.pop())
        runtime.start_loops()

    os.register_at_fork(after_in_child=in_worker)
    # Python's default starts workers that load the program from its file, and there is none.
    multiprocessing.set_start_method("fork")


def main():
    # Model code that parses arguments must not find ours.
    last_job = int(sys.argv.pop())
    with out_of_reach():
        requests = os.fdopen(os.dup(0), "rb")
        replies = os.fdopen(os.dup(1), "wb")
        null = os.open(os.devnull, os.O_RDWR)
        origin = Path.cwd()
        runtime = Runtime(reap_orphans=prepare_linux())
        jobs = Jobs(runtime, origin / "bg", last_job)
    for descriptor in (0, 1, 2):
        _ = os.dup2(null, descriptor)
    # The controller stops the kernel with SIGKILL; a model's `pkill` or `kill` of its own listener must not.
    for number in (signal.SIGTERM, signal.SIGHUP):
        _ = signal.signal(number, ignore)

    def interrupt(_signum: int, _frame: FrameType | None):
        """SIGINT reaches running code as usual. Between calls it must not end the kernel."""
        if runtime.watchdog.armed:
            raise KeyboardInterrupt

    _ = signal.signal(signal.SIGINT, interrupt)
    streams = (Router(1), Router(2))
    builtin = helpers(runtime, jobs)
    # Python's exit() closes stdin before raising, which breaks a later input().
    installed = {**builtin, "exit": sys.exit, "quit": sys.exit}
    prepare_workers(runtime, [requests.fileno(), replies.fileno()])
    # As in a script, `import` finds the files model code writes. Last, so none can hide a library.
    sys.path.append(str(origin))
    # A real module, because pickle and multiprocessing look up the model's functions and classes in it.
    module = sys.modules["__main__"] = ModuleType("__main__")
    namespace = vars(module)
    reminders = Reminders(builtin)
    names = Names()
    # A fork of the kernel can return from model code. Only the kernel answers.
    owner = os.getpid()
    try:
        with requests, replies:
            _ = replies.write(b"\n")
            replies.flush()
            for request in requests:
                number, seconds, encoded = request.split(b" ")
                code = base64.b64decode(encoded).decode()
                runtime.call = call = CallState(int(number))
                # Each call starts with the kernel's streams and helpers, whatever earlier calls replaced.
                sys.stdout, sys.stderr = streams
                for name, value in installed.items():
                    setattr(builtins, name, value)
                file = call_file(origin, call.number)
                save_code(file.with_suffix(".py"), code)
                reminders.begin(namespace)
                names.begin(namespace)
                captured = capture(
                    partial(execute, code, namespace, runtime, call),
                    int(seconds),
                    file,
                    runtime.watchdog,
                    null,
                )
                runtime.call = None
                if os.getpid() != owner:
                    os._exit(captured.status)
                changed = names.end(namespace, call.number, None if captured.status else call.tree)
                reply = {
                    "call": call.number,
                    "status": captured.status,
                    "head": text(captured.head),
                    "tail": text(captured.tail),
                    "cut": captured.cut,
                    "saved": captured.saved,
                    "kept": names.saved(namespace, changed) if captured.status else "",
                    "names": names.inventory(namespace),
                    "reminders": reminders.end(namespace, call.tree),
                    "jobs": jobs.notes(),
                    "last_job": jobs.last,
                }
                _ = replies.write(ENCODE(reply).encode("utf-8", "replace") + b"\n")
                replies.flush()
    finally:
        jobs.close()
