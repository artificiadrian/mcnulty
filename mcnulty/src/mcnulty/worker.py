import base64
import os
import select
import shutil
import signal
import subprocess
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from time import monotonic

from pydantic import BaseModel, Field

from mcnulty.kernel import HEADER_BYTES, LENGTH_BYTES, OUTPUT_BYTES

CALL_SECONDS = 300
# Longer than any run, so a model's timeout cannot overflow the kernel's alarm.
MAX_CALL_SECONDS = 86_400
# The kernel stops a call itself. This much later the controller gives up on it.
GRACE_SECONDS = 30
# The kernel runs on the first python3 on PATH, which in the image is the machine's own Python and not the
# controller's environment, so it imports what the model installs. Its source travels as an argument.
KERNEL = files("mcnulty").joinpath("kernel.py").read_text(encoding="utf-8")


def timeout_help(work: str):
    return (
        f"Seconds before the call is stopped; null means {CALL_SECONDS}. Estimate how long the {work} "
        + "will run and set the timeout well above that for long work such as scans, brute force or "
        + "large downloads, so the call finishes instead of being cut off."
    )


class Timed(BaseModel, frozen=True, extra="forbid", strict=True):
    """A tool call with a time limit. Subclasses add the payload the call runs. The timeout is required but
    nullable, the form strict tool schemas use for an optional value. Tested."""

    timeout: int | None

    @property
    def seconds(self):
        return min(max(1, self.timeout or CALL_SECONDS), MAX_CALL_SECONDS)


class Script(Timed, frozen=True):
    """A run_python call: code for the persistent interpreter."""

    code: str
    timeout: int | None = Field(description=timeout_help("code"))


class Command(Timed, frozen=True):
    """A run_shell call: a command for a fresh bash in the working folder."""

    command: str
    timeout: int | None = Field(description=timeout_help("command"))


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


@contextmanager
def session(workspace: Path):
    """Start a fresh interpreter in `workspace` and yield a function that runs one script in it."""
    workspace.mkdir(parents=True, exist_ok=True)
    python = shutil.which("python3")
    if python is None:
        message = "No python3 on PATH to run model code"
        raise SessionError(message)
    process = subprocess.Popen(  # noqa: S603 - the machine's python3 and the kernel's own source.
        [python, "-u", "-c", KERNEL],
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

    def run(request: Script | Command):
        nonlocal calls
        calls += 1
        # The kernel runs code in the persistent interpreter and a command in a fresh bash. One counter
        # numbers both kinds, so the saved files in calls/ match the kernel's own numbering.
        kind, payload = (b"sh", request.command) if isinstance(request, Command) else (b"py", request.code)
        line = f"{request.seconds} ".encode() + kind + b" " + base64.b64encode(payload.encode()) + b"\n"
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
        full = (workspace / "calls" / f"{calls:04d}.out").resolve() if truncated else None
        return Execution(data[:OUTPUT_BYTES].decode(errors="replace"), status, truncated, full, state)

    try:
        yield run
    finally:
        # Stop the interpreter and whatever it started, such as a browser. macOS refuses to signal a
        # group whose leader has exited but is not yet reaped.
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        _ = process.wait()
        requests.close()
        output.close()
