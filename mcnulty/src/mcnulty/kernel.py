"""Run as the controller's child process on the machine's own Python, so it uses only the standard library.

Each request arrives on stdin as one line: the call's time limit in seconds, a space and the base64 code.
Each reply leaves on stdout: the exit status, the output up to the cap, and the names the namespace holds.
Every call's full output is kept in a file under the starting directory.
"""

import base64
import ctypes
import os
import shutil
import signal
import subprocess
import sys
import traceback
from collections.abc import Callable, Sized
from contextlib import suppress
from functools import partial
from pathlib import Path
from threading import Lock, Thread
from time import sleep
from types import FrameType, ModuleType
from typing import cast

LENGTH_BYTES = 2
HEADER_BYTES = 1 + 2 * LENGTH_BYTES  # Exit status, output length and state length.
OUTPUT_BYTES = 8 * 1024
"""Up to one byte more is sent, to show truncation, so OUTPUT_BYTES + 1 must fit in LENGTH_BYTES."""
LINGER_SECONDS = 1
STATE_CHARACTERS = 600
"""Per list of names. The oldest names give way first."""
CONTAINERS = (list, tuple, dict, set, frozenset)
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


def execute_shell(command: str, origin: Path):
    """Run one command in a fresh bash in the starting directory, so shell state never carries over. Its
    output is captured by the same pipe as Python code. bash leads its own process group, so a timeout stops
    the command and every process it started, backgrounded ones included, while earlier calls' groups stay."""
    bash = shutil.which("bash")
    if bash is None:
        print("bash is not available on this machine", file=sys.stderr)
        return 127
    # The machine is the boundary. stdin is closed, so an interactive prompt gets end of input and exits.
    process = subprocess.Popen(  # noqa: S603
        [bash, "-c", command], cwd=origin, stdin=subprocess.DEVNULL, start_new_session=True
    )
    try:
        return process.wait() % 256
    except CallTimeout as error:
        print(error, file=sys.stderr)
        # SIGKILL the whole group, which a trap cannot block, then reap the leader.
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        with suppress(ProcessLookupError):
            _ = process.wait()
        return 1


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


def capture(run: Callable[[], int], state: Callable[[], bytes], seconds: int, transcript: Path):
    """Run one call, capturing its combined output and stopping it after `seconds`. `run` returns the exit
    status; `state` describes what persists afterwards, which is empty for a stateless shell call."""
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
        status = run()
    finally:
        _ = signal.alarm(0)
        _ = os.dup2(0, 1)
        _ = os.dup2(0, 2)
        # A process left running, such as a browser, holds the pipe open, so the end never comes.
        thread.join(LINGER_SECONDS)
        with lock:
            returned = True
            result = bytes(output)
    names = state()
    lengths = len(result).to_bytes(LENGTH_BYTES) + len(names).to_bytes(LENGTH_BYTES)
    return bytes([status]) + lengths + result + names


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
            seconds, kind, encoded = request.split(b" ", 2)
            payload = base64.b64decode(encoded).decode()
            transcript = origin / "calls" / f"{number:04d}.out"
            if kind == b"sh":
                # A shell call keeps no names, so its state is empty.
                run, state = partial(execute_shell, payload, origin), bytes
            else:
                run, state = partial(execute, payload, namespace), partial(describe, namespace)
            reply = capture(run, state, int(seconds), transcript)
            _ = replies.write(reply)
            replies.flush()


if __name__ == "__main__":
    main()
