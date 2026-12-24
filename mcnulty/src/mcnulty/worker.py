import base64
import os
import select
import shutil
import signal
import subprocess
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from functools import partial
from importlib.resources import as_file, files
from itertools import count
from pathlib import Path
from time import monotonic

from pydantic import BaseModel, Field, NonNegativeInt, PositiveInt, ValidationError

from mcnulty.kernel import OUTPUT_BYTES, call_file, descendants, kill_all

CALL_SECONDS = 300
# Longer than any run, so a model's timeout cannot overflow the kernel's alarm.
MAX_CALL_SECONDS = 86_400
# The kernel stops a call itself. This much later the controller gives up on it.
GRACE_SECONDS = 30
# A reply holds at most OUTPUT_BYTES of output, two name lists, reminders and a jobs line. JSON escapes
# grow them.
REPLY_BYTES = 64 * OUTPUT_BYTES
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


# A run call. The timeout is required but nullable, the form strict tool schemas use for an optional value.
# A docstring here would reach the model as the schema's description.
class Script(BaseModel, frozen=True, extra="forbid", strict=True):
    code: str
    timeout: int | None = Field(description=timeout_help("code"))

    @property
    def seconds(self):
        return min(max(1, self.timeout or CALL_SECONDS), MAX_CALL_SECONDS)


class KernelReply(BaseModel, frozen=True, extra="forbid", strict=True):
    """One reply line from the kernel, validated once here."""

    call: PositiveInt
    status: int = Field(ge=0, le=255)
    head: str
    tail: str
    """Empty unless bytes were cut between head and tail."""
    cut: NonNegativeInt
    saved: bool
    """Whether the call's full output reached its file."""
    names: str
    reminders: tuple[str, ...]
    jobs: str


@dataclass(frozen=True, slots=True)
class Execution:
    call: int
    """The call's number, which names its file in calls/."""
    output: str
    """What the model sees of the call's output: all of it, or its start and end around a cut marker."""
    exit_code: int = 0
    truncated: bool = False
    state: str = ""
    """The names the interpreter holds after the call, when they changed since the last reply."""
    jobs: str = ""
    """Background jobs still running or finished since the last reply."""
    reminders: tuple[str, ...] = ()
    """What the call rebuilt although it already exists."""

    @property
    def message(self):
        header = f"[call {self.call}, exit {self.exit_code}]" if self.exit_code else f"[call {self.call}]"
        lines = (f"jobs: {self.jobs}" if self.jobs else "", self.state, *self.reminders)
        footer = "".join(f"\n[{line}]" for line in lines if line)
        return f"{header}\n{self.output}{footer}"


def execution(reply: KernelReply, workspace: Path):
    output = reply.head
    if reply.cut:
        full = call_file(workspace, reply.call).resolve()
        where = f"full output is {full}" if reply.saved else "the full output could not be saved"
        output = f"{reply.head}\n[… {reply.cut} bytes cut; {where} …]\n{reply.tail}"
    return Execution(
        reply.call, output, reply.status, bool(reply.cut), reply.names, reply.jobs, reply.reminders
    )


class SessionError(RuntimeError):
    """The interpreter stopped responding. Its namespace cannot be recovered."""


def read_line(descriptor: int, deadline: float):
    """One reply line. Reads a byte at a time so nothing after the line is consumed."""
    data = bytearray()
    while not data.endswith(b"\n"):
        ready, _, _ = select.select([descriptor], [], [], max(0, deadline - monotonic()))
        if not ready:
            message = "Python interpreter did not stop the call"
            raise SessionError(message)
        chunk = os.read(descriptor, 1)
        if not chunk:
            message = "Python interpreter exited during execution"
            raise SessionError(message)
        data.extend(chunk)
        if len(data) > REPLY_BYTES:
            message = "Invalid Python interpreter response"
            raise SessionError(message)
    return bytes(data)


def write_all(descriptor: int, data: bytes, deadline: float):
    """Write a request. A stalled interpreter stops reading, so the write needs the reply's deadline."""
    view = memoryview(data)
    while view:
        _, ready, _ = select.select([], [descriptor], [], max(0, deadline - monotonic()))
        if not ready:
            message = "Python interpreter did not stop the call"
            raise SessionError(message)
        try:
            view = view[os.write(descriptor, view) :]
        except BrokenPipeError as error:
            message = "Python interpreter exited during execution"
            raise SessionError(message) from error


def stop_tree(root: int):
    # Frozen, the interpreter cannot start processes while its tree is stopped. SIGKILL still ends it.
    with suppress(ProcessLookupError, PermissionError):
        os.kill(root, signal.SIGSTOP)
    kill_all(partial(descendants, root))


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
    os.set_blocking(requests.fileno(), False)
    calls = count(1)

    def run(request: Script):
        expected = next(calls)
        deadline = monotonic() + request.seconds + GRACE_SECONDS
        line = f"{request.seconds} ".encode() + base64.b64encode(request.code.encode()) + b"\n"
        write_all(requests.fileno(), line, deadline)
        try:
            reply = KernelReply.model_validate_json(read_line(replies, deadline))
        except ValidationError as error:
            message = "Invalid Python interpreter response"
            raise SessionError(message) from error
        if reply.call != expected:
            # Another process wrote on the reply pipe, so replies no longer match calls.
            message = f"Python interpreter answered call {reply.call} for call {expected}"
            raise SessionError(message)
        return execution(reply, workspace)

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
