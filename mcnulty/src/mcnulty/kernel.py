"""Run as the controller's child process on the machine's own Python, so it uses only the standard library.

Each request arrives on stdin as one line: the call's time limit in seconds, a space and the base64 code.
Each reply leaves on stdout. Output past the cap is kept in a file under the starting directory.
"""

import base64
import ctypes
import os
import shutil
import signal
import subprocess
import sys
import traceback
from contextlib import suppress
from pathlib import Path
from threading import Lock, Thread
from time import sleep
from types import FrameType

LENGTH_BYTES = 2
HEADER_BYTES = 1 + LENGTH_BYTES  # Exit status followed by the output length.
OUTPUT_BYTES = 32 * 1024
"""Up to one byte more is sent, to show truncation, so OUTPUT_BYTES + 1 must fit in LENGTH_BYTES."""
LINGER_SECONDS = 1
# Linux prctl operation. Orphans of this process are reparented here instead of to init.
PR_SET_CHILD_SUBREAPER = 36


class CallTimeout(BaseException):
    """A BaseException, so `except Exception` in the model's code does not swallow it."""


def adopt_orphans():
    """On Linux, a double fork stays under this process, so a timeout can still stop it."""
    if sys.platform != "linux":
        return
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong)
    libc.prctl.restype = ctypes.c_int
    # A host that refuses the call still runs. Ordinary children remain visible without it.
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        return


def remember(found: dict[int, list[int]], parent: int, pid: int):
    children = found.get(parent)
    if children is None:
        children = []
        found[parent] = children
    children.append(pid)


def parents():
    """Each process id's children. Linux reads /proc; other hosts ask ps, which macOS has."""
    found: dict[int, list[int]] = {}
    if Path("/proc").is_dir():
        for entry in Path("/proc").iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                text = (entry / "stat").read_text(encoding="utf-8")
            except OSError:
                continue
            tail = text.rsplit(")", 1)
            fields = tail[1].split() if len(tail) == 2 else []
            if len(fields) > 1:
                remember(found, int(fields[1]), int(entry.name))
        return found
    ps = shutil.which("ps")
    if ps is None:
        message = "ps is required to find child processes"
        raise RuntimeError(message)
    # which() returns an absolute path. ps is the host's process list, not model input.
    listing = subprocess.run(  # noqa: S603
        [ps, "-ax", "-o", "pid=,ppid="], capture_output=True, text=True, check=True
    )
    for line in listing.stdout.splitlines():
        pid, parent = (int(part) for part in line.split())
        remember(found, parent, pid)
    return found


def descendants(root: int):
    found: list[int] = []
    queue = [root]
    seen = {root}
    tree = parents()
    while queue:
        for child in tree.get(queue.pop(), ()):
            if child not in seen:
                seen.add(child)
                found.append(child)
                queue.append(child)
    return found


def stop_new_children(existing: set[int]):
    """Stop processes this call started, and leave processes an earlier call left running."""
    for _ in range(5):
        started = [pid for pid in descendants(os.getpid()) if pid not in existing]
        if not started:
            return
        for pid in started:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        sleep(0.05)


def execute(code: str, namespace: dict[str, object]):
    existing = set(descendants(os.getpid()))
    try:
        # A name of its own keeps the kernel's source out of the model's tracebacks.
        exec(compile(code, "<call>", "exec"), namespace)  # noqa: S102 - the machine is the boundary.
    except SystemExit as error:
        if error.code is None:
            return 0
        if isinstance(error.code, int):
            return error.code % 256
        print(error.code, file=sys.stderr)
        return 1
    except CallTimeout as error:
        print(error, file=sys.stderr)
        stop_new_children(existing)
        return 1
    except BaseException as error:
        # Leave out this function's frame, so the model sees only its own code.
        if error.__traceback__ is not None:
            _ = error.with_traceback(error.__traceback__.tb_next)
        traceback.print_exception(error)
        return 1
    return 0


def capture(code: str, namespace: dict[str, object], seconds: int, transcript: Path):
    reader, writer = os.pipe()
    output = bytearray()
    lock = Lock()
    returned = False
    transcript.parent.mkdir(parents=True, exist_ok=True)

    def drain():
        # Keep draining after the reply cap and after the call, so no writer blocks on a full pipe.
        # Only bytes from before the call returns are kept; the rest is discarded.
        with transcript.open("wb") as sink:
            while chunk := os.read(reader, 65536):
                with lock:
                    keep = not returned
                    if keep:
                        room = OUTPUT_BYTES + 1 - len(output)
                        if room > 0:
                            output.extend(chunk[:room])
                if keep:
                    _ = sink.write(chunk)
        os.close(reader)

    def stop(_signum: int, _frame: FrameType | None):
        message = (
            f"The call was stopped after {seconds} seconds. Earlier assignments are kept. "
            "Processes started by this call were stopped."
        )
        raise CallTimeout(message)

    thread = Thread(target=drain, daemon=True)
    thread.start()
    # Redirect the descriptors so child processes and native writes are captured too.
    _ = os.dup2(writer, 1)
    _ = os.dup2(writer, 2)
    os.close(writer)
    _ = signal.signal(signal.SIGALRM, stop)
    _ = signal.alarm(seconds)
    try:
        status = execute(code, namespace)
    finally:
        _ = signal.alarm(0)
        _ = os.dup2(0, 1)
        _ = os.dup2(0, 2)
        # A process left running, such as a browser, holds the pipe open, so the end never comes.
        thread.join(LINGER_SECONDS)
        with lock:
            returned = True
            result = bytes(output)
        if len(result) <= OUTPUT_BYTES:
            transcript.unlink(missing_ok=True)
            with suppress(OSError):
                transcript.parent.rmdir()
    return bytes([status]) + len(result).to_bytes(LENGTH_BYTES) + result


def main():
    # Keep the protocol on private descriptors, which child processes do not inherit.
    requests = os.fdopen(os.dup(0), "rb")
    replies = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_RDWR)
    for descriptor in (0, 1, 2):
        _ = os.dup2(null, descriptor)
    os.close(null)
    adopt_orphans()
    origin = Path.cwd()
    namespace: dict[str, object] = {"__name__": "__main__"}
    with requests, replies:
        for number, request in enumerate(requests, start=1):
            seconds, code = request.split(b" ", 1)
            transcript = origin / "calls" / f"{number:04d}.out"
            reply = capture(base64.b64decode(code).decode(), namespace, int(seconds), transcript)
            _ = replies.write(reply)
            replies.flush()


if __name__ == "__main__":
    main()
