import base64
import os
import select
import shutil
import signal
import subprocess
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from functools import partial
from itertools import count
from pathlib import Path
from time import monotonic
from typing import IO, cast

from pydantic import BaseModel, Field, NonNegativeInt, PositiveInt, ValidationError

from mcnulty.kernel.capture import OUTPUT_BYTES, Saved, call_file
from mcnulty.kernel.processes import descendants, kill_all
from mcnulty.kernel.streams import SAVED_BYTES
from mcnulty.kernel.watchdog import STOP_SIGNAL
from mcnulty.tool import Script

# The kernel stops a call itself. This much later the controller gives up on it.
GRACE_SECONDS = 30
NUDGE_SECONDS = 3
"""After a call's deadline, when the controller sends the stop signal itself."""
# A reply holds at most OUTPUT_BYTES of output, the name lists, reminders and a jobs line. JSON escapes
# grow them.
REPLY_BYTES = 64 * OUTPUT_BYTES
# The kernel runs on the first python3 on PATH, which in the image is the machine's own Python and not the
# controller's environment, so it imports what the model installs. It runs from its file, so `ps` shows a
# path instead of its source.
KERNEL = Path(__file__).with_name("kernel") / "__main__.py"


class KernelReply(BaseModel, frozen=True, extra="forbid", strict=True):
    """One reply line from the kernel, validated once here."""

    call: PositiveInt
    status: int = Field(ge=0, le=255)
    head: str
    tail: str
    """Empty unless bytes were cut between head and tail."""
    cut: NonNegativeInt
    saved: Saved
    """Whether the call's full output reached its file."""
    kept: str
    """The names that a call which failed had saved."""
    names: str
    """All names the interpreter holds."""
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
    whole: bool = True
    """Whether the call's file holds all of its output."""
    kept: str = ""
    """The names that a call which failed or timed out had saved before it stopped."""
    names: str = ""
    """All names the interpreter holds after the call. The model sees them only once its context was
    shortened."""
    jobs: str = ""
    """Background jobs still running or finished since the last reply."""
    reminders: tuple[str, ...] = ()
    """What the call rebuilt although it already exists."""

    @property
    def message(self):
        header = f"[call {self.call}, exit {self.exit_code}]" if self.exit_code else f"[call {self.call}]"
        lines = (
            f"saved before the stop: {self.kept}" if self.kept else "",
            f"jobs: {self.jobs}" if self.jobs else "",
            *self.reminders,
        )
        footer = "".join(f"\n[{line}]" for line in lines if line)
        return f"{header}\n{self.output}{footer}"


def execution(reply: KernelReply, workspace: Path):
    output = reply.head
    if reply.cut:
        full = call_file(workspace, reply.call).resolve()
        where = {
            Saved.ALL: f"full output is {full}",
            Saved.START: f"the first {SAVED_BYTES // 1024**3} GiB of it are in {full}",
            Saved.PART: "the full output could not be saved",
        }[reply.saved]
        output = f"{reply.head}\n[… {reply.cut} bytes cut; {where} …]\n{reply.tail}"
    return Execution(
        call=reply.call,
        output=output,
        exit_code=reply.status,
        truncated=bool(reply.cut),
        whole=reply.saved is Saved.ALL,
        kept=reply.kept,
        names=reply.names,
        jobs=reply.jobs,
        reminders=reply.reminders,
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
    process = subprocess.Popen(  # noqa: S603 - the machine's python3 and the kernel's own file.
        [python, "-u", "-P", str(KERNEL)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        cwd=workspace,
        start_new_session=True,
    )
    requests, output = cast("IO[bytes]", process.stdin), cast("IO[bytes]", process.stdout)
    replies = output.fileno()
    os.set_blocking(requests.fileno(), False)
    calls = count(1)

    def run(request: Script):
        expected = next(calls)
        deadline = monotonic() + request.seconds + GRACE_SECONDS
        line = f"{request.seconds} ".encode() + base64.b64encode(request.code.encode()) + b"\n"
        write_all(requests.fileno(), line, deadline)
        if not select.select([replies], [], [], request.seconds + NUDGE_SECONDS)[0]:
            process.send_signal(STOP_SIGNAL)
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
