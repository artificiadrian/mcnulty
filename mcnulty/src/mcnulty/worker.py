import base64
import os
import select
import shutil
import signal
import subprocess
import sys
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from itertools import count
from pathlib import Path
from time import monotonic
from typing import IO, cast

from pydantic import BaseModel, Field, NonNegativeInt, PositiveInt, ValidationError

from mcnulty.archive import save
from mcnulty.kernel.capture import OUTPUT_BYTES, Saved, call_file, read_transcript, text
from mcnulty.kernel.linux import adopt_orphans, memory_kills
from mcnulty.kernel.processes import descendants, kill_all, kill_group
from mcnulty.kernel.streams import SAVED_BYTES
from mcnulty.kernel.watchdog import STOP_SIGNAL
from mcnulty.prompts import after_loss
from mcnulty.tool import Script

# The kernel stops a call itself. This much later the controller gives up on it.
GRACE_SECONDS = 30
NUDGE_SECONDS = 3
"""After a call's deadline, when the controller sends the stop signal itself."""
START_SECONDS = 30
EXIT_SECONDS = 2
"""For an interpreter that stopped answering, to see whether it has ended."""
STOP_ROUNDS = 200
"""About ten seconds."""
# A reply holds at most OUTPUT_BYTES of output, the name lists, reminders and a jobs line. JSON escapes
# grow them.
REPLY_BYTES = 64 * OUTPUT_BYTES
# The kernel runs on the first python3 on PATH, which in the image is the machine's own Python and not the
# controller's environment, so it imports what the model installs. It runs from its file, so `ps` shows a
# path instead of its source.
KERNEL = Path(__file__).with_name("kernel") / "__main__.py"


class Cause(StrEnum):
    """Why an interpreter was lost."""

    MEMORY = "out_of_memory"
    """It was killed while Linux recorded a kill for memory, which is as sure as it gets."""
    SIGNAL = "signal"
    EXIT = "exit"
    NOT_STOPPED = "not_stopped"
    BAD_REPLY = "bad_reply"


@dataclass(frozen=True, slots=True)
class Loss:
    """How a call lost the interpreter."""

    cause: Cause
    detail: str
    """A sentence for the model."""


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
    last_job: NonNegativeInt
    """The highest job number so far, also of earlier interpreters."""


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
    loss: Loss | None = None
    """Set when the call lost the interpreter. The next call runs in a fresh one."""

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


def joined(head: str, tail: str, cut: int, where: str):
    """An output as the model sees it, with a marker when bytes were cut."""
    return f"{head}\n[… {cut} bytes cut; {where} …]\n{tail}" if cut else head


def execution(reply: KernelReply, workspace: Path):
    full = call_file(workspace, reply.call).resolve()
    where = {
        Saved.ALL: f"full output is {full}",
        Saved.START: f"the first {SAVED_BYTES // 1024**3} GiB of it are in {full}",
        Saved.PART: "the full output could not be saved",
    }[reply.saved]
    return Execution(
        call=reply.call,
        output=joined(reply.head, reply.tail, reply.cut, where),
        exit_code=reply.status,
        truncated=bool(reply.cut),
        whole=reply.saved is Saved.ALL,
        kept=reply.kept,
        names=reply.names,
        jobs=reply.jobs,
        reminders=reply.reminders,
    )


def lost_execution(number: int, code: str, loss: Loss, workspace: Path, *, ran: bool):
    """The result of a call that lost the interpreter, from what the call had saved."""
    # Not resolved with the file's name, because model code may have made that a link.
    file = call_file(workspace.resolve(), number)
    # Its file is missing when the interpreter never got the call.
    save(file.with_suffix(".py"), code.encode())
    if not ran:
        save(file, b"")
    captured = read_transcript(file)
    output = joined(text(captured.head), text(captured.tail), captured.cut, f"the saved output is {file}")
    if output and not output.endswith("\n"):
        output += "\n"
    if not ran:
        state = "It had ended before this call, so the code did not run."
    elif output:
        state = "The output above may be incomplete."
    else:
        state = "No output of this call was saved."
    return Execution(
        call=number,
        output=f"{output}{loss.detail} {state}\n{after_loss(workspace.resolve(), number)}",
        exit_code=1,
        truncated=bool(captured.cut),
        whole=not ran,
        loss=loss,
    )


class SessionError(RuntimeError):
    """No interpreter could start."""

    def __init__(self, message: str = "", loss: Loss | None = None):
        super().__init__(message)
        self.loss: Loss | None = loss
        """Why the one before it was lost."""


class Broken(Exception):
    """The exchange with the interpreter failed. An interpreter that has ended explains it better."""

    def __init__(self, cause: Cause, detail: str):
        super().__init__(detail)
        self.loss: Loss = Loss(cause, detail)


def not_stopped():
    detail = (
        f"The call did not stop within {GRACE_SECONDS} seconds of its time limit, so the interpreter was "
        "stopped."
    )
    return Broken(Cause.NOT_STOPPED, detail)


def closed():
    detail = "The interpreter closed its connection to McNulty, so it was stopped."
    return Broken(Cause.BAD_REPLY, detail)


def unreadable():
    detail = "The interpreter's reply could not be read, so it was stopped."
    return Broken(Cause.BAD_REPLY, detail)


def read_line(descriptor: int, deadline: float):
    """One reply line. Reads a byte at a time so nothing after the line is consumed."""
    data = bytearray()
    while not data.endswith(b"\n"):
        ready, _, _ = select.select([descriptor], [], [], max(0, deadline - monotonic()))
        if not ready:
            raise not_stopped()
        chunk = os.read(descriptor, 1)
        if not chunk:
            raise closed()
        data.extend(chunk)
        if len(data) > REPLY_BYTES:
            raise unreadable()
    return bytes(data)


def write_all(descriptor: int, data: bytes, deadline: float):
    """Write a request. A stalled interpreter stops reading, so the write needs the reply's deadline."""
    view = memoryview(data)
    while view:
        _, ready, _ = select.select([], [descriptor], [], max(0, deadline - monotonic()))
        if not ready:
            raise not_stopped()
        try:
            view = view[os.write(descriptor, view) :]
        except BrokenPipeError as error:
            raise closed() from error


@dataclass(frozen=True, slots=True)
class Interpreter:
    process: subprocess.Popen[bytes]

    @property
    def requests(self):
        return cast("IO[bytes]", self.process.stdin)

    @property
    def replies(self):
        return cast("IO[bytes]", self.process.stdout)


def start(python: str, workspace: Path, last_job: int):
    """A fresh interpreter in `workspace` that is ready for calls. Its jobs are numbered after `last_job`."""
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        # -P keeps the kernel's folder off sys.path, so McNulty's modules cannot shadow ones such as `trace`.
        process = subprocess.Popen(  # noqa: S603 - the machine's python3 and the kernel's own file.
            [python, "-u", "-P", str(KERNEL), str(last_job)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=workspace,
            start_new_session=True,
        )
    except OSError as error:
        raise SessionError(str(error)) from error
    interpreter = Interpreter(process)
    try:
        os.set_blocking(interpreter.requests.fileno(), False)
        _ = read_line(interpreter.replies.fileno(), monotonic() + START_SECONDS)
    except Broken as error:
        code = exit_status(process)
        _ = stop(interpreter)
        message = "it was not ready in time" if code is None else f"it {ending(code)}"
        raise SessionError(message) from error
    except BaseException:
        _ = stop(interpreter)
        raise
    return interpreter


def ask(interpreter: Interpreter, number: int, request: Script):
    """Run one call and return the interpreter's reply. Raises Broken when none came that belongs to it."""
    requests, replies = interpreter.requests.fileno(), interpreter.replies.fileno()
    deadline = monotonic() + request.seconds + GRACE_SECONDS
    line = f"{number} {request.seconds} ".encode() + base64.b64encode(request.code.encode()) + b"\n"
    write_all(requests, line, deadline)
    if not select.select([replies], [], [], request.seconds + NUDGE_SECONDS)[0]:
        interpreter.process.send_signal(STOP_SIGNAL)
    try:
        reply = KernelReply.model_validate_json(read_line(replies, deadline))
    except ValidationError as error:
        raise unreadable() from error
    if reply.call != number:
        # Another process wrote on the reply pipe, so replies no longer match calls.
        detail = f"The interpreter answered call {reply.call} in place of this one, so it was stopped."
        raise Broken(Cause.BAD_REPLY, detail)
    return reply


def exit_status(process: subprocess.Popen[bytes]):
    """None when the interpreter still runs. Its pipes close shortly before it has ended."""
    with suppress(subprocess.TimeoutExpired):
        return process.wait(EXIT_SECONDS)
    return None


def ending(code: int):
    """How a process ended, by its exit status in the form of subprocess."""
    if code >= 0:
        return f"exited with status {code}"
    name = signal.Signals(-code).name if -code in signal.Signals else f"signal {-code}"
    return f"was killed by {name}"


def why_lost(code: int, killed: int, *, ran: bool):
    """Why an interpreter with exit status `code` ended. `killed` counts the processes that Linux killed for
    memory meanwhile. A child can be the one, so only an interpreter that ended by SIGKILL may have been."""
    detail = f"The interpreter {ending(code)}."
    if code == -signal.SIGKILL and killed:
        when = "During" if ran else "Before"
        processes = "1 process" if killed == 1 else f"{killed} processes"
        among = "that process" if killed == 1 else "one of them"
        detail += (
            f" {when} this call, Linux killed {processes} in this container because memory ran out, so the "
            f"interpreter was probably {among}."
        )
        return Loss(Cause.MEMORY, detail)
    return Loss(Cause.SIGNAL if code < 0 else Cause.EXIT, detail)


def stop_tree(root: int):
    # Frozen, the interpreter cannot start processes while its tree is stopped. SIGKILL still ends it.
    with suppress(ProcessLookupError, PermissionError):
        os.kill(root, signal.SIGSTOP)
    _ = kill_all(partial(descendants, root))


def stop(interpreter: Interpreter):
    """Stop the interpreter and whatever it started, such as a browser or a background process in a session
    of its own, which the interpreter's group signal misses. Returns whether all of it is known to be gone.

    While the interpreter lives, it adopts orphans on Linux, so stopping its tree catches double forks. Once
    it has ended, they belong to the controller, which has no other children. Outside Linux, processes that
    left the group of an interpreter that has ended stay out of reach."""
    process = interpreter.process
    if process.returncode is None:
        stop_tree(process.pid)
        process.kill()
        _ = process.wait()
    # macOS refuses to signal a group whose leader has exited but is not yet reaped.
    kill_group(process.pid)
    interpreter.requests.close()
    interpreter.replies.close()
    if sys.platform != "linux":
        return True
    # A process that held much memory takes a while to end.
    gone = kill_all(partial(descendants, os.getpid()), STOP_ROUNDS)
    with suppress(ChildProcessError):
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass
    return gone


def highest_log(workspace: Path):
    """The highest job number among the logs."""
    names = (file.stem for file in (workspace / "bg").glob("*.out"))
    return max((int(name) for name in names if name.isdecimal()), default=0)


@contextmanager
def session(workspace: Path):
    """Start an interpreter in `workspace` and yield a function that runs one script in it. When a script
    loses the interpreter, the function starts a fresh one and says so in the result. It raises SessionError
    when none starts."""
    python = shutil.which("python3")
    if python is None:
        message = "No python3 on PATH to run model code"
        raise SessionError(message)
    _ = adopt_orphans()
    interpreter = start(python, workspace, 0)
    numbers = count(1)
    last_job = 0
    killed = memory_kills()

    def run(request: Script):
        nonlocal interpreter, last_job, killed
        number = next(numbers)
        ran = interpreter.process.poll() is None
        if ran:
            killed = memory_kills()
        try:
            reply = ask(interpreter, number, request)
        except Broken as broken:
            code = exit_status(interpreter.process)
            loss = broken.loss if code is None else why_lost(code, memory_kills() - killed, ran=ran)
            try:
                if not stop(interpreter):
                    message = "processes of the old one could not be stopped"
                    raise SessionError(message)  # noqa: TRY301 - handled like a failed start.
                # The lost call may have started jobs that no reply counted.
                last_job = max(last_job, highest_log(workspace))
                interpreter = start(python, workspace, last_job)
            except SessionError as error:
                message = f"{loss.detail} No new interpreter could start: {error}."
                raise SessionError(message, loss) from error
            result = lost_execution(number, request.code, loss, workspace, ran=ran)
        else:
            last_job = reply.last_job
            result = execution(reply, workspace)
        killed = memory_kills()
        return result

    try:
        yield run
    finally:
        _ = stop(interpreter)
