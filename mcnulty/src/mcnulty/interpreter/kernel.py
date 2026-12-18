"""Run as the controller's child process on the machine's own Python, so it uses only the standard library.

Each request arrives on stdin as one line: the call's time limit in seconds, a space and the base64 code.
Each reply leaves on stdout: the exit status, the output up to the cap, and the names the namespace holds.
Every call's full output is kept in a file under the starting directory.
"""

import base64
import ctypes
import fcntl
import os
import select
import shutil
import signal
import subprocess
import sys
import termios
import traceback
from collections.abc import Sized
from contextlib import suppress
from pathlib import Path
from struct import Struct
from threading import Lock, Thread
from time import sleep
from types import FrameType, ModuleType
from typing import cast

HEADER = Struct("!BHH")  # Exit status, output length and state length.
OUTPUT_BYTES = 8 * 1024
"""One extra byte signals truncation."""
LINGER_SECONDS = 1
STATE_CHARACTERS = 600
"""Per list of names. The oldest names give way first."""
CONTAINERS = (list, tuple, dict, set, frozenset)
# Linux prctl operation. Orphans of this process are reparented here instead of to init.
PR_SET_CHILD_SUBREAPER = 36


def transcript_path(workspace: Path, number: int):
    return workspace / "calls" / f"{number:04d}.out"


def encode_request(seconds: int, code: str):
    return f"{seconds} ".encode() + base64.b64encode(code.encode()) + b"\n"


def decode_request(request: bytes):
    seconds, code = request.split(b" ", 1)
    return int(seconds), base64.b64decode(code).decode()


def decode_header(header: bytes):
    if len(header) != HEADER.size:
        message = "Short Python interpreter header"
        raise ValueError(message)
    status, size, state_size = cast("tuple[int, int, int]", HEADER.unpack(header))
    if size > OUTPUT_BYTES + 1:
        message = "Invalid Python interpreter response"
        raise ValueError(message)
    return status, size, state_size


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


def kind(name: str, value: object):
    if isinstance(value, type):
        return f"{name} (class)"
    if callable(value):
        return f"{name}()"
    label = type(value).__name__
    if isinstance(value, CONTAINERS):
        return f"{name} ({label} of {len(cast('Sized', value))})"
    return f"{name} ({label})"


def newest(names: list[str]):
    kept: list[str] = []
    length = 0
    for name in reversed(names):
        length += len(name) + 2
        if length > STATE_CHARACTERS:
            break
        kept.append(name)
    hidden = len(names) - len(kept)
    return ([f"{hidden} earlier"] if hidden else []) + kept[::-1]


def describe(namespace: dict[str, object]):
    """The names the model's code bound, oldest first, so each reply shows what persists."""
    defined: list[str] = []
    imported: list[str] = []
    for name, value in list(namespace.items()):
        if name.startswith("_"):
            continue
        try:
            if isinstance(value, ModuleType):
                imported.append(name)
            else:
                defined.append(kind(name, value))
        except Exception:
            defined.append(name)
    parts = [
        f"{label}: {', '.join(newest(names))}"
        for label, names in (("defined", defined), ("imported", imported))
        if names
    ]
    return "; ".join(parts).encode()


def queued_bytes(reader: int):
    buffer = bytes(ctypes.sizeof(ctypes.c_int))
    return int.from_bytes(fcntl.ioctl(reader, termios.FIONREAD, buffer), sys.byteorder)


def capture(code: str, namespace: dict[str, object], seconds: int, transcript: Path):
    reader, writer = os.pipe()
    output = bytearray()
    lock = Lock()
    returned = False
    closed = False
    failures: list[Exception] = []
    transcript.parent.mkdir(parents=True, exist_ok=True)

    def save(chunk: bytes):
        if failures:
            return
        try:
            if sink.write(chunk) != len(chunk):
                failures.append(OSError("Short transcript write"))
        except Exception as error:
            # Keep draining so the writer can finish even when the disk is full.
            failures.append(error)
        room = OUTPUT_BYTES + 1 - len(output)
        if room > 0:
            output.extend(chunk[:room])

    def drain():
        nonlocal closed
        try:
            while True:
                # Wait outside the lock. A background child can keep the pipe open indefinitely.
                _ = select.select([reader], [], [])
                with lock:
                    chunk = os.read(reader, 65536)
                    if not chunk:
                        return
                    if not returned:
                        save(chunk)
        except Exception as error:
            with lock:
                failures.append(error)
        finally:
            with lock:
                closed = True
                os.close(reader)

    def stop(_signum: int, _frame: FrameType | None):
        message = (
            f"The call was stopped after {seconds} seconds. Earlier assignments are kept. "
            "Processes started by this call were stopped."
        )
        raise CallTimeout(message)

    # Close and flush the transcript before replying, even when a child keeps the pipe open.
    with transcript.open("wb") as sink:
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
            thread.join(LINGER_SECONDS)
            with lock:
                returned = True
                if not closed:
                    # Take the bytes already queued. Later writes belong to a background process.
                    remaining = queued_bytes(reader)
                    while remaining:
                        chunk = os.read(reader, remaining)
                        if not chunk:
                            message = "Incomplete interpreter transcript"
                            raise OSError(message)
                        save(chunk)
                        remaining -= len(chunk)
                if failures:
                    raise failures[0]
                result = bytes(output)
    state = describe(namespace)
    return HEADER.pack(status, len(result), len(state)) + result + state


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
            seconds, code = decode_request(request)
            reply = capture(code, namespace, seconds, transcript_path(origin, number))
            _ = replies.write(reply)
            replies.flush()


if __name__ == "__main__":
    main()
