import base64
import os
import select
import shutil
import signal
import subprocess
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from importlib.resources import as_file, files
from pathlib import Path
from time import monotonic, sleep

from pydantic import BaseModel, Field

from mcnulty.kernel import HEADER_BYTES, LENGTH_BYTES, OUTPUT_BYTES, descendants

CALL_SECONDS = 300
# Longer than any run, so a model's timeout cannot overflow the kernel's alarm.
MAX_CALL_SECONDS = 86_400
# The kernel stops a call itself. This much later the controller gives up on it.
GRACE_SECONDS = 30
# The kernel runs on the first python3 on PATH, which in the image is the machine's own Python and not the
# controller's environment, so it imports what the model installs. It runs from its file, so `ps` shows a
# path instead of its source.
KERNEL = files("mcnulty").joinpath("kernel.py")


def timeout_help(work: str):
    return (
        f"Seconds before the call is stopped; null means {CALL_SECONDS}. Estimate how long the {work} "
        + "will run and set the timeout well above that for long work such as scans, brute force or "
        + "large downloads, so the call finishes instead of being cut off."
    )


class Script(BaseModel, frozen=True, extra="forbid", strict=True):
    """A run call: code for the persistent interpreter. The timeout is required but nullable, the form
    strict tool schemas use for an optional value. Tested."""

    code: str
    timeout: int | None = Field(description=timeout_help("code"))

    @property
    def seconds(self):
        return min(max(1, self.timeout or CALL_SECONDS), MAX_CALL_SECONDS)


@dataclass(frozen=True, slots=True)
class Execution:
    output: str
    exit_code: int = 0
    truncated: bool = False
    full: Path | None = None
    """The saved full output, named in the reply when it was cut. None when the output fit."""
    state: str = ""
    """The names the interpreter holds after the call, as the kernel lists them."""

    @property
    def message(self):
        prefix = f"[exit {self.exit_code}]\n" if self.exit_code else ""
        where = f"; full output is {self.full}" if self.full else ""
        suffix = f"\n[output truncated{where}]" if self.truncated else ""
        state = f"\n[{self.state}]" if self.state else ""
        return prefix + self.output + suffix + state


class SessionError(RuntimeError):
    """The interpreter stopped responding. Its namespace cannot be recovered."""


def read_exactly(descriptor: int, size: int, deadline: float):
    data = bytearray()
    while len(data) < size:
        ready, _, _ = select.select([descriptor], [], [], max(0, deadline - monotonic()))
        if not ready:
            message = "Python interpreter did not stop the call"
            raise SessionError(message)
        chunk = os.read(descriptor, size - len(data))
        if not chunk:
            message = "Python interpreter exited during execution"
            raise SessionError(message)
        data.extend(chunk)
    return bytes(data)


def stop_tree(root: int):
    # Frozen, the interpreter cannot start processes while its tree is stopped. SIGKILL still ends it.
    with suppress(ProcessLookupError, PermissionError):
        os.kill(root, signal.SIGSTOP)
    for _ in range(5):
        found = descendants(root)
        if not found:
            return
        for pid in found:
            with suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        sleep(0.05)


@contextmanager
def session(workspace: Path):
    """Start a fresh interpreter in `workspace` and yield a function that runs one script in it."""
    workspace.mkdir(parents=True, exist_ok=True)
    python = shutil.which("python3")
    if python is None:
        message = "No python3 on PATH to run model code"
        raise SessionError(message)
    # -P keeps the kernel's folder off sys.path, so McNulty's modules cannot shadow ones such as `trace`.
    with as_file(KERNEL) as kernel:
        process = subprocess.Popen(  # noqa: S603 - the machine's python3 and the kernel's own file.
            [python, "-u", "-P", str(kernel)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=workspace,
            start_new_session=True,
        )
    requests, output = process.stdin, process.stdout
    if requests is None or output is None:
        process.kill()
        message = "Python interpreter started without pipes"
        raise SessionError(message)
    replies = output.fileno()
    calls = 0

    def run(request: Script):
        nonlocal calls
        calls += 1
        line = f"{request.seconds} ".encode() + base64.b64encode(request.code.encode()) + b"\n"
        try:
            _ = requests.write(line)
            requests.flush()
        except BrokenPipeError as error:
            message = "Python interpreter exited during execution"
            raise SessionError(message) from error
        deadline = monotonic() + request.seconds + GRACE_SECONDS
        header = read_exactly(replies, HEADER_BYTES, deadline)
        status = header[0]
        size, state_size = (
            int.from_bytes(header[1 : 1 + LENGTH_BYTES]),
            int.from_bytes(header[1 + LENGTH_BYTES :]),
        )
        if size > OUTPUT_BYTES + 1:
            message = "Invalid Python interpreter response"
            raise SessionError(message)
        data = read_exactly(replies, size, deadline)
        state = read_exactly(replies, state_size, deadline).decode(errors="replace") if state_size else ""
        truncated = size > OUTPUT_BYTES
        saved = (workspace / "calls" / f"{calls:04d}.out").resolve()
        # Saving is best effort, so a cut reply names the file only when it exists.
        full = saved if truncated and saved.is_file() else None
        return Execution(data[:OUTPUT_BYTES].decode(errors="replace"), status, truncated, full, state)

    try:
        yield run
    finally:
        # Stop the interpreter and whatever it started, such as a browser or a background process in a
        # session of its own, which the interpreter's group signal misses. On Linux the interpreter adopts
        # orphans, so stopping its tree while it lives catches double forks. After the interpreter is lost
        # its orphans are out of reach, and the caller's teardown must stop them. macOS refuses to signal a
        # group whose leader has exited but is not yet reaped.
        stop_tree(process.pid)
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        _ = process.wait()
        requests.close()
        output.close()
