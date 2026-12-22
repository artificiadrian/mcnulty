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

from pydantic import BaseModel, Field, NonNegativeInt, PositiveInt, ValidationError

from mcnulty.kernel import descendants

CALL_SECONDS = 300
# Longer than any run, so a model's timeout cannot overflow the kernel's alarm.
MAX_CALL_SECONDS = 86_400
# The kernel stops a call itself. This much later the controller gives up on it.
GRACE_SECONDS = 30
# A reply holds at most 8 KiB of output, two name lists and a jobs line. JSON escapes can grow them.
REPLY_BYTES = 1024 * 1024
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
    jobs: str


@dataclass(frozen=True, slots=True)
class Execution:
    output: str
    """What the model sees of the call's output: all of it, or its start and end around a cut marker."""
    exit_code: int = 0
    truncated: bool = False
    full: Path | None = None
    """The saved full output, named in the reply when it was cut. None when it fit or was not saved."""
    state: str = ""
    """The names the interpreter holds after the call, as the kernel lists them."""
    jobs: str = ""
    """Background jobs still running or finished since the last reply."""
    call: int = 0
    """The call's number, which names its file in calls/. Zero for a call that never reached the kernel."""

    @property
    def message(self):
        header = f"[call {self.call}, exit {self.exit_code}]" if self.exit_code else f"[call {self.call}]"
        footer = "".join(f"\n[{line}]" for line in (self.jobs, self.state) if line)
        return f"{header}\n{self.output}{footer}"


def execution(reply: KernelReply, workspace: Path):
    full = (workspace / "calls" / f"{reply.call:04d}.out").resolve()
    if not reply.cut:
        return Execution(reply.head, reply.status, state=reply.names, jobs=reply.jobs, call=reply.call)
    where = f"full output is {full}" if reply.saved else "the full output could not be saved"
    output = f"{reply.head}\n[… {reply.cut} bytes cut; {where} …]\n{reply.tail}"
    return Execution(
        output, reply.status, True, full if reply.saved else None, reply.names, reply.jobs, reply.call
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

    def run(request: Script):
        line = f"{request.seconds} ".encode() + base64.b64encode(request.code.encode()) + b"\n"
        try:
            _ = requests.write(line)
            requests.flush()
        except BrokenPipeError as error:
            message = "Python interpreter exited during execution"
            raise SessionError(message) from error
        deadline = monotonic() + request.seconds + GRACE_SECONDS
        try:
            reply = KernelReply.model_validate_json(read_line(replies, deadline))
        except ValidationError as error:
            message = "Invalid Python interpreter response"
            raise SessionError(message) from error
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
