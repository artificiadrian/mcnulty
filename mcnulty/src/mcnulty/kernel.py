"""Run as the controller's child process on the machine's own Python, so it uses only the standard library.

Each request arrives on stdin as one line: the call's time limit in seconds, a space and the base64 code.
Each reply leaves on stdout as one JSON line: the call's number and exit status, the start and end of its
output with the number of bytes cut between them, the names the namespace holds when they changed, a
reminder when the call rebuilt something that exists and the state of background jobs. Every call's full
output is kept in a file under the starting directory.

Two asyncio event loops run on their own threads for the whole task. The model loop runs top-level `await`
and `bg` tasks, which keep running between calls. The helper loop runs every command, from `sh`, `ash` and
`bg`; model code never runs on it, so a task that blocks the model loop cannot stall them. The helpers are
builtins, so a model's own name only shadows one and `del` brings it back.

Model code can replace almost anything in this process, so the kernel binds what it needs before any model
code runs and writes its own messages straight to the descriptors.
"""

import ast
import asyncio
import base64
import builtins
import codecs
import ctypes
import inspect
import io
import json
import os
import reprlib
import shutil
import signal
import subprocess
import sys
import threading
import traceback
from collections.abc import Callable, Collection, Coroutine, Generator, Iterator, Sized
from concurrent import futures
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from html.parser import HTMLParser
from itertools import count
from pathlib import Path
from threading import Condition, Lock, Thread
from time import monotonic, sleep
from types import CodeType, FrameType, ModuleType
from typing import BinaryIO, cast, final, override
from urllib.parse import urljoin

HEAD_BYTES = 4 * 1024
TAIL_BYTES = 4 * 1024
OUTPUT_BYTES = HEAD_BYTES + TAIL_BYTES
"""A reply keeps a call's whole output up to this size, and otherwise its first and last bytes."""
LINGER_SECONDS = 1
"""How long `sh` and a call wait for writers that outlive them."""
STATE_CHARACTERS = 600
"""Per list of names, and for the jobs line. The oldest entries give way first."""
CAPTURE_BYTES = 4 * 1024 * 1024
"""Per stream of an `sh` result and per job read, so a retained result cannot fill memory."""
REPEAT_SECONDS = 2
"""After a call's deadline, how often the stop repeats until the call has ended."""
REAP_SECONDS = 1
BEAT_SECONDS = 0.5
LAG_SECONDS = 2
"""A loop silent this long is blocked by code that does not await, and the reply says so."""
LABEL_CHARACTERS = 40
SHOWN_FAILURES = 3
REMINDERS = 2
"""Per kind and task, so a model that prefers its own version is not nagged."""
CONTAINERS = (list, tuple, dict, set, frozenset)
PROTOCOL_DESCRIPTORS = 200
"""The kernel's own descriptors start here, above the range that `closerange` recipes sweep."""
STOP_SIGNAL = signal.SIGUSR2
"""Ends a call at its deadline. Model code uses SIGALRM for its own timeouts, so the call timeout must not
share that timer."""
# Linux prctl operations.
PR_SET_DUMPABLE = 4
PR_SET_NAME = 15
PR_SET_CHILD_SUBREAPER = 36

ENCODE = json.JSONEncoder(ensure_ascii=False).encode
FORMAT_ERROR = traceback.TracebackException.from_exception
SHORT = reprlib.Repr(maxstring=LABEL_CHARACTERS, maxother=LABEL_CHARACTERS, maxlevel=2)


class CallTimeout(BaseException):
    """A BaseException, so `except Exception` in the model's code does not swallow it."""


def call_file(root: Path, number: int):
    """Where a call's full output is saved. The worker names it in replies and the prompt describes it."""
    return root / "calls" / f"{number:04d}.out"


def prepare_linux():
    """On Linux: adopt orphans, so a double fork stays under this process and a timeout can still stop it;
    take a name that `pkill python3` misses; and be the OOM killer's first choice, with every model process,
    so memory pressure never takes the controller. Returns whether orphans are adopted."""
    if sys.platform != "linux":
        return False
    with suppress(OSError):
        _ = Path("/proc/self/oom_score_adj").write_text("1000", encoding="ascii")
    _ = prctl(PR_SET_NAME, b"mcnulty-kernel")
    # A host that refuses still runs. Ordinary children remain visible without it.
    return prctl(PR_SET_CHILD_SUBREAPER, 1)


def prctl(option: int, argument: int | bytes):
    """Linux's prctl with one argument. Returns whether it succeeded."""
    call = cast("Callable[..., int]", ctypes.CDLL(None, use_errno=True).prctl)
    value = ctypes.c_char_p(argument) if isinstance(argument, bytes) else ctypes.c_ulong(argument)
    zero = ctypes.c_ulong(0)
    return call(ctypes.c_int(option), value, zero, zero, zero) == 0


@dataclass(frozen=True, slots=True)
class Process:
    parent: int
    group: int
    zombie: bool


BG_GROUPS: set[int] = set()
"""The groups of `bg` commands and of `ash` commands run by `bg` tasks. A call timeout spares their members,
even orphans of a job that has exited. Changed only on the helper loop."""


def processes():
    """Every process with its parent, group and whether it is a zombie. Linux reads /proc; other hosts ask
    ps, which macOS has."""
    found: dict[int, Process] = {}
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
            if len(fields) > 2:
                found[int(entry.name)] = Process(int(fields[1]), int(fields[2]), fields[0] == "Z")
        return found
    ps = shutil.which("ps")
    if ps is None:
        message = "ps is required to find child processes"
        raise RuntimeError(message)
    # which() returns an absolute path. ps is the host's process list, not model input.
    listing = subprocess.run(  # noqa: S603
        [ps, "-ax", "-o", "pid=,ppid=,pgid=,stat="], capture_output=True, text=True, check=True
    )
    for line in listing.stdout.splitlines():
        pid, parent, group, state = line.split(maxsplit=3)
        found[int(pid)] = Process(int(parent), int(group), state.startswith("Z"))
    return found


def below(table: dict[int, Process], root: int, keep: Collection[int] = ()):
    """The live processes under `root`. A process in `keep` is left out with everything under it."""
    children: dict[int, list[int]] = {}
    for pid, process in table.items():
        if not process.zombie:
            children.setdefault(process.parent, []).append(pid)
    found: list[int] = []
    queue = [root]
    while queue:
        for child in children.get(queue.pop(), ()):
            if child not in keep:
                found.append(child)
                queue.append(child)
    return found


def descendants(root: int):
    return below(processes(), root)


def kill_all(find: Callable[[], list[int]]):
    """SIGKILL what `find` returns until it returns nothing, so processes forked meanwhile go too."""
    for _ in range(5):
        found = find()
        if not found:
            return
        for pid in found:
            with suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        sleep(0.05)


def reap(table: dict[int, Process]):
    """Collect exited orphans this process adopted. A group leader is a child this process started, which
    its Popen waits for, and the interpreter's own group holds the model's Popen children, so both are left.
    Every other member was adopted, and unreaped it holds a slot of the container's pid limit."""
    me, own = os.getpid(), os.getpgid(0)
    for pid, process in table.items():
        if process.zombie and process.parent == me and process.group not in (pid, own):
            with suppress(ChildProcessError):
                _ = os.waitpid(pid, os.WNOHANG)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """What already ran when a call started, so its timeout stops only what the call started."""

    existing: frozenset[int]
    groups: frozenset[int]
    """Groups of processes that existed, except the interpreter's own, which the model's Popen children
    share. An orphan keeps its group, so an earlier process's double fork stays spared."""


def snapshot():
    table = processes()
    reap(table)
    existing = below(table, os.getpid())
    own = os.getpgid(0)
    return Snapshot(frozenset(existing), frozenset(table[pid].group for pid in existing) - {own})


def stop_new_children(before: Snapshot):
    """Stop processes this call started. Spare what existed before it, everything under that, and `bg`
    commands with everything they start."""

    def started():
        table = processes()
        spared = before.groups | BG_GROUPS
        keep = before.existing | {pid for pid, process in table.items() if process.group in spared}
        return below(table, os.getpid(), keep)

    kill_all(started)


def bash():
    found = shutil.which("bash")
    if found is None:
        message = "bash is not available on this machine"
        raise FileNotFoundError(message)
    return found


def kill_group(pid: int):
    """SIGKILL a whole group, which a trap cannot block."""
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


def running_loop():
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def write_all(descriptor: int, data: bytes):
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view) :]


def report(text: str):
    """Write the kernel's own message to the call's output, whatever the model did to sys.stderr."""
    with suppress(OSError):
        write_all(2, text.encode("utf-8", "backslashreplace"))


SINK: ContextVar[tuple[BinaryIO, BinaryIO] | None] = ContextVar("sink", default=None)
"""A `bg` job's log files, set inside its task. Its prints go there instead of into whichever call is current,
and its commands are spared by call timeouts like the job."""
CALL: ContextVar[int | None] = ContextVar("call", default=None)
"""The number of the call whose coroutine, or a task it started, is running. None outside calls."""


@final
class Router(io.TextIOBase):
    """sys.stdout or sys.stderr. A `bg` task's writes go to its log. Writes from the coroutine of a call
    that has ended are dropped, so a timed-out call cannot print into later ones. All others go to the
    descriptor, which the current call captures. Native writes to the descriptor bypass this."""

    encoding = "utf-8"

    def __init__(self, descriptor: int, current: Callable[[], int]):
        super().__init__()
        self.descriptor = descriptor
        self.current = current
        self.buffer = BinaryRouter(self)

    def send(self, data: bytes):
        sink = SINK.get()
        if sink is not None:
            # A log that is closed or full loses the text, never the task.
            with suppress(OSError, ValueError):
                _ = sink[self.descriptor - 1].write(data)
            return
        owner = CALL.get()
        if owner is None or owner == self.current():
            write_all(self.descriptor, data)

    @override
    def write(self, s: str, /) -> int:
        self.send(s.encode("utf-8", "backslashreplace"))
        return len(s)

    @override
    def fileno(self):
        return self.descriptor

    @override
    def writable(self):
        return True


@final
class BinaryRouter(io.RawIOBase):
    """`sys.stdout.buffer`: bytes routed like text."""

    def __init__(self, text: Router):
        super().__init__()
        self.text = text

    @override
    def write(self, b: object, /) -> int:
        data = bytes(cast("bytes", b))
        self.text.send(data)
        return len(data)

    @override
    def writable(self):
        return True


def size(count: int):
    if count < 1024:
        return f"{count} B"
    if count < 1024 * 1024:
        return f"{count / 1024:.0f} KB"
    return f"{count / 1024 / 1024:.0f} MB"


def cut(text: str):
    return text if len(text) <= LABEL_CHARACTERS else text[: LABEL_CHARACTERS - 1] + "…"


@dataclass(frozen=True, slots=True)
class Result:
    """What `sh`, `ash` and a job's `read` return. Each stream keeps at most CAPTURE_BYTES."""

    stdout: str
    stderr: str
    returncode: int | None
    """The child's exit status, negative for a signal as in subprocess. None while a job runs."""
    note: str = ""
    """Why the output is incomplete, such as a timeout. Empty when nothing went wrong."""

    @override
    def __str__(self):
        return self.stdout + self.stderr

    @override
    def __repr__(self):
        status = "running" if self.returncode is None else f"exit {self.returncode}"
        streams = f"{size(len(self.stdout.encode()))} stdout, {size(len(self.stderr.encode()))} stderr"
        return f"<Result {status}, {streams}>"

    @property
    def problem(self):
        """The note and a nonzero exit status, or empty when the command succeeded."""
        notes = [self.note] if self.note else []
        if self.returncode:
            notes.append(f"exit {self.returncode}")
        return "; ".join(notes)

    def display(self):
        """The output as a final expression shows it, with the problem when there is one."""
        joint = "\n" if self.stdout and self.stderr and not self.stdout.endswith("\n") else ""
        text = self.stdout + joint + self.stderr
        if self.problem:
            text += ("" if not text or text.endswith("\n") else "\n") + f"[{self.problem}]"
        return text.removesuffix("\n")


@final
class Kept:
    """The first CAPTURE_BYTES of a stream."""

    def __init__(self):
        self.data = bytearray()
        self.cut = False

    def add(self, chunk: bytes):
        room = CAPTURE_BYTES - len(self.data)
        self.cut = self.cut or len(chunk) > room
        self.data.extend(chunk[: max(room, 0)])

    def text(self):
        return self.data.decode(errors="replace")


def checked(cmd: object):
    if not isinstance(cmd, str):
        message = "sh() and ash() take one command string; for a list of arguments use shlex.join(args)"
        raise TypeError(message)
    return cmd


async def command(cmd: str, timeout: float | None, in_job: bool) -> Result:
    """Run `cmd` with a fresh bash in the interpreter's current directory and environment. Runs on the
    helper loop. A command still running after `timeout` seconds is stopped with every process in its group.
    """
    # The machine is the boundary. stdin is closed, so an interactive prompt gets end of input and exits.
    process = await asyncio.create_subprocess_exec(
        bash(),
        "-c",
        cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    if in_job:
        BG_GROUPS.add(process.pid)
    out, err = Kept(), Kept()
    detached = False

    async def read(stream: asyncio.StreamReader, into: Kept):
        while chunk := await stream.read(65536):
            if not detached:
                into.add(chunk)

    readers = [
        asyncio.ensure_future(read(cast("asyncio.StreamReader", stream), into))
        for stream, into in ((process.stdout, out), (process.stderr, err))
    ]
    notes: list[str] = []
    try:
        try:
            async with asyncio.timeout(timeout):
                _ = await process.wait()
        except TimeoutError:
            kill_group(process.pid)
            notes.append(f"stopped after {timeout} seconds")
            _ = await process.wait()
        _, pending = await asyncio.wait(readers, timeout=LINGER_SECONDS)
    except BaseException:
        # Cancelled by the caller's timeout or cancellation: the command goes with it.
        kill_group(process.pid)
        raise
    if pending:
        # The readers keep draining and drop what they read, so a lingering writer never blocks.
        detached = True
        notes.append("a process it started still writes; its later output is dropped, so use bg() for it")
    if out.cut or err.cut:
        notes.append(f"kept the first {CAPTURE_BYTES} bytes of each stream")
    return Result(out.text(), err.text(), cast("int", process.returncode), "; ".join(notes))


async def detached(cmd: str, logs: tuple[BinaryIO, BinaryIO]) -> int:
    """A `bg` command: a fresh bash writing to the job's logs. Runs on the helper loop."""
    # The machine is the boundary.
    process = await asyncio.create_subprocess_exec(
        bash(),
        "-c",
        cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=logs[0],
        stderr=logs[1],
        start_new_session=True,
    )
    BG_GROUPS.add(process.pid)
    try:
        return await process.wait()
    except BaseException:
        kill_group(process.pid)
        raise


@final
class Job:
    """A `bg` job: a shell command on the helper loop or a coroutine on the model loop, which keeps running
    between calls. Its stdout and stderr go to files under WORKSPACE/bg, and each reply reports it while it
    runs and once when it ends."""

    def __init__(
        self,
        number: int,
        label: str,
        directory: Path,
        work: Callable[[tuple[BinaryIO, BinaryIO]], Coroutine[object, object, object]],
        loop: asyncio.AbstractEventLoop,
        *,
        command: bool,
    ):
        directory.mkdir(parents=True, exist_ok=True)
        self.number = number
        self.label = label
        self.command = command
        self.paths = (directory / f"{number:04d}.out", directory / f"{number:04d}.err")
        self.offsets = [0, 0]
        self.decoders = [codecs.getincrementaldecoder("utf-8")(errors="replace") for _ in range(2)]
        self.started = monotonic()
        self.reported = False
        self.logs: tuple[BinaryIO, BinaryIO] = (
            self.paths[0].open("wb", buffering=0),
            self.paths[1].open("wb", buffering=0),
        )
        self.loop = loop
        self.task: asyncio.Task[object] | None = None
        self.future: Future[object] = asyncio.run_coroutine_threadsafe(self.run(work(self.logs)), loop)
        self.future.add_done_callback(self.close)

    async def run(self, work: Coroutine[object, object, object]):
        self.task = asyncio.current_task()
        _ = SINK.set(self.logs)
        return await work

    def close(self, future: Future[object]):
        if not future.cancelled() and (error := future.exception()) is not None:
            with suppress(OSError, ValueError):
                _ = self.logs[1].write(format_error(error).encode("utf-8", "backslashreplace"))
        for log in self.logs:
            with suppress(OSError):
                log.close()

    @property
    def done(self):
        return self.future.done()

    def status(self):
        """How it ended, such as `exit 0` or `failed: ValueError: x`. Only called when done."""
        if self.future.cancelled():
            return "cancelled"
        error = self.future.exception()
        if error is not None:
            return f"failed: {type(error).__name__}: {error}"[:120]
        value = self.future.result()
        return f"exit {value}" if self.command else f"returned {short(value)}"

    def result(self):
        """The command's exit status or the coroutine's return value. Re-raises its error. Raises while
        the job runs."""
        if not self.done:
            message = f"job {self.number} is still running; wait for it with wait(job) or check job.done"
            raise RuntimeError(message)
        return self.future.result()

    def cancel(self):
        """Cancel the job at its next await; a command is stopped with its group. Outside async code, wait
        up to LINGER_SECONDS for it to end."""
        task = self.task
        _ = self.future.cancel() if task is None else self.loop.call_soon_threadsafe(task.cancel)
        if running_loop() is None:
            _ = futures.wait([self.future], LINGER_SECONDS)

    def __await__(self) -> Generator[object, None, object]:
        # Shielded, so a waiter's timeout or cancellation leaves the job running.
        return asyncio.shield(asyncio.wrap_future(self.future)).__await__()

    def read(self):
        """Output written since the last read, up to CAPTURE_BYTES per stream; the rest comes next time."""
        datas: list[bytes] = []
        for index, path in enumerate(self.paths):
            with path.open("rb") as stream:
                _ = stream.seek(self.offsets[index])
                datas.append(stream.read(CAPTURE_BYTES))
        texts = [decoder.decode(data) for decoder, data in zip(self.decoders, datas, strict=True)]
        # Advance only once the text exists, so an interrupted read loses nothing.
        for index, data in enumerate(datas):
            self.offsets[index] += len(data)
        finished = self.command and self.done and not self.future.cancelled() and not self.future.exception()
        return Result(texts[0], texts[1], cast("int", self.future.result()) if finished else None)

    def unread(self):
        total = 0
        for path, offset in zip(self.paths, self.offsets, strict=True):
            with suppress(OSError):
                total += max(0, path.stat().st_size - offset)
        return total

    def summary(self, done: bool):
        state = self.status() if done else f"running for {age(monotonic() - self.started)}"
        unread = self.unread()
        return f"{self.number} {self.label} {state}" + (f", {size(unread)} unread" if unread else "")

    @override
    def __repr__(self):
        name = self.paths[0].stem
        return f"<job {self.summary(self.done)}; output in WORKSPACE/bg/{name}.out and .err>"


def age(seconds: float):
    if seconds < 120:
        return f"{seconds:.0f} s"
    return f"{seconds / 60:.0f} min"


def short(value: object):
    try:
        return cut(SHORT.repr(value))
    except Exception as error:  # Any repr may fail, and the summary must not.
        return f"<repr failed: {type(error).__name__}>"


def text_of(value: object) -> str:
    """The text of a string, bytes, an `sh` Result's stdout or an HTTP response's body."""
    if isinstance(value, Result):
        return value.stdout
    if isinstance(value, str):
        return value
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode(errors="replace")
    text = getattr(value, "text", None)
    if isinstance(text, str):
        return text
    message = f"expected text, bytes, a Result or an HTTP response, not {type(value).__name__}"
    raise TypeError(message)


def as_json(value: object) -> object:
    """Parse JSON from text, bytes, an `sh` Result's stdout or an HTTP response's body."""
    return cast("object", json.loads(text_of(value)))


SUBMITS = frozenset(("submit", "button", "image", "reset"))


@final
class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.forms: list[dict[str, object]] = []
        self.fields: dict[str, str] = {}
        self.options: dict[str, list[str]] = {}
        self.buttons: list[str] = []
        self.select: str | None = None
        self.textarea: str | None = None
        self.in_form = False

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        found = {name: value or "" for name, value in attrs}
        for attribute in ("href", "src", "action"):
            if found.get(attribute):
                self.links.append(found[attribute])
        name = found.get("name")
        if tag == "form":
            self.in_form = True
            self.fields, self.options, self.buttons = {}, {}, []
            self.forms.append({
                "action": found.get("action", ""),
                "method": found.get("method", "get").lower(),
                "enctype": found.get("enctype", "application/x-www-form-urlencoded"),
                "fields": self.fields,
                "options": self.options,
                "buttons": self.buttons,
            })  # fmt: skip
        elif tag == "option" and self.select is not None:
            value = found.get("value", "")
            self.options[self.select].append(value)
            if "selected" in found or not self.options[self.select][:-1]:
                self.fields[self.select] = value
        elif not self.in_form or name is None:
            return
        elif tag == "button" or (tag == "input" and found.get("type", "text").lower() in SUBMITS):
            self.buttons.append(f"{name}={found.get('value', '')}")
        elif tag == "input":
            kind = found.get("type", "text").lower()
            toggle = kind in ("checkbox", "radio")
            if not toggle or "checked" in found:
                _ = self.fields.setdefault(name, found.get("value", "on" if toggle else ""))
        elif tag == "select":
            self.select = name
            self.options[name] = []
            _ = self.fields.setdefault(name, "")
        elif tag == "textarea":
            self.textarea = name
            self.fields[name] = ""

    @override
    def handle_data(self, data: str):
        if self.textarea is not None:
            self.fields[self.textarea] += data

    @override
    def handle_endtag(self, tag: str):
        if tag == "form":
            self.in_form = False
        elif tag == "select":
            self.select = None
        elif tag == "textarea":
            self.textarea = None


def parse_page(value: object):
    parser = PageParser()
    parser.feed(text_of(value))
    parser.close()
    base = cast("object", getattr(value, "url", None))
    if base is not None and not isinstance(value, str | bytes | bytearray | Result):
        # A response knows where it came from, so its links can be absolute.
        parser.links = [urljoin(str(base), link) for link in parser.links]
        for form in parser.forms:
            form["action"] = urljoin(str(base), cast("str", form["action"]))
    return parser


def find_links(value: object) -> list[str]:
    """Every href, src and form action in an HTML page, in page order. Absolute when given a response."""
    return parse_page(value).links


def find_forms(value: object) -> list[dict[str, object]]:
    """Each form in an HTML page: action, lowercase method, enctype, fields with their initial values,
    each select's option values and the submit buttons as name=value."""
    return parse_page(value).forms


@final
class Watchdog:
    """Owns the call timeout. At the deadline its thread stops the processes the call started, cancels the
    call's helper work and signals the main thread, then signals again every REPEAT_SECONDS until the call
    ends, so code that swallows one stop or blocks while unwinding is stopped again. Model code cannot
    cancel it with `signal.alarm`."""

    def __init__(self, expire: Callable[[Snapshot], None]):
        self.expire = expire
        self.changed = Condition(Lock())
        self.generation = 0
        self.deadline: float | None = None
        self.armed = False
        """Set and cleared only by the main thread, so the stop never lands after the call has ended."""
        self.expired = False
        self.before = Snapshot(frozenset(), frozenset())
        self.message = ""
        self.main = threading.main_thread().ident or 0
        _ = signal.signal(STOP_SIGNAL, self.handle)
        Thread(target=self.watch, daemon=True).start()

    def arm(self, seconds: int, before: Snapshot):
        with self.changed:
            self.generation += 1
            self.deadline = monotonic() + seconds
            self.expired = False
            self.before = before
            self.message = (
                f"The call was stopped after {seconds} seconds. Earlier assignments are kept. "
                "Processes started by this call were stopped, except bg jobs.\n"
            )
            self.changed.notify()
        self.armed = True

    def disarm(self):
        """End the call's watch and return whether it reached its deadline. The call may end on its own
        once its children are stopped, before the stop reaches it, so the caller reports the timeout from
        this."""
        while True:
            try:
                self.armed = False
                with self.changed:
                    self.deadline = None
            except CallTimeout:
                # Raised before `armed` was cleared. Once it is, no stop follows.
                continue
            return self.expired

    @property
    def stopping(self):
        return self.armed and self.expired

    def handle(self, _signum: int, _frame: FrameType | None):
        # No lock: the main thread may hold it in arm or disarm when the signal arrives.
        if self.stopping:
            raise CallTimeout(self.message)

    def watch(self):
        with self.changed:
            while True:
                deadline = self.deadline
                if deadline is None:
                    _ = self.changed.wait()
                    continue
                left = deadline - monotonic()
                if left > 0:
                    _ = self.changed.wait(left)
                    continue
                generation = self.generation
                if not self.expired:
                    self.expired = True
                    before = self.before
                    self.changed.release()
                    try:
                        # Stop children first, so threads blocked on them return and the call can end.
                        self.expire(before)
                    finally:
                        _ = self.changed.acquire()
                if self.deadline is not None and self.generation == generation:
                    signal.pthread_kill(self.main, STOP_SIGNAL)
                    _ = self.changed.wait(REPEAT_SECONDS)


@final
class Runtime:
    """The interpreter's long-lived state: the two event loop threads, the call timeout, the jobs and the
    helpers."""

    def __init__(self, origin: Path, *, reap_orphans: bool = False):
        self.origin = origin
        self.jobs: list[Job] = []
        self.numbers = count(1)
        self.call = 0
        """The current call's number, or 0 between calls."""
        self.call_task: asyncio.Task[object] | None = None
        self.pending: set[Future[object]] = set()
        """The current call's helper work, cancelled at its deadline."""
        self.failures: list[tuple[str, Result]] = []
        """The current call's failed commands, for the footer when the reply does not show them."""
        self.shown: list[Result] = []
        self.tree: ast.Module | None = None
        """The current call's code, or None when it does not parse."""
        self.loop = asyncio.new_event_loop()
        """The model loop: top-level await and `bg` tasks."""
        self.helper_loop = asyncio.new_event_loop()
        """Commands. Model code never runs here."""
        self.beat = monotonic()
        self.watchdog = Watchdog(self.expire)
        for loop in (self.loop, self.helper_loop):
            Thread(target=spin, args=(loop,), daemon=True).start()
        _ = self.loop.call_soon_threadsafe(self.heartbeat)
        if reap_orphans:
            _ = self.helper_loop.call_soon_threadsafe(self.reaper)

    def heartbeat(self):
        self.beat = monotonic()
        _ = self.loop.call_later(BEAT_SECONDS, self.heartbeat)

    def reaper(self):
        with suppress(Exception):
            table = processes()
            reap(table)
            # Runs on the helper loop, the only place that adds groups, so none is added meanwhile.
            BG_GROUPS.intersection_update({process.group for process in table.values() if not process.zombie})
        _ = self.helper_loop.call_later(REAP_SECONDS, self.reaper)

    def expire(self, before: Snapshot):
        stop_new_children(before)
        for future in list(self.pending):
            _ = future.cancel()

    def on_model_loop(self):
        return running_loop() is self.loop

    def submit(self, work: Coroutine[object, object, object]) -> Future[object]:
        """Run helper work on the helper loop. Work outside `bg` jobs belongs to the call: after the deadline
        it is refused, and at the deadline it is cancelled."""
        if SINK.get() is not None:
            return asyncio.run_coroutine_threadsafe(work, self.helper_loop)
        if self.watchdog.stopping:
            work.close()
            raise CallTimeout(self.watchdog.message)
        future = asyncio.run_coroutine_threadsafe(work, self.helper_loop)
        self.pending.add(future)
        future.add_done_callback(self.pending.discard)
        return future

    def ran(self, cmd: str, result: Result):
        if SINK.get() is None and result.returncode:
            self.failures.append((cmd, result))
        return result

    def helpers(self) -> dict[str, object]:
        def sh(cmd: str, timeout: float | None = None) -> Result:
            """Run `cmd` with a fresh bash in the interpreter's current directory and environment, and return
            its stdout, stderr and exit status. A command still running after `timeout` seconds is stopped
            with every process in its group; the call goes on."""
            work = command(checked(cmd), timeout, SINK.get() is not None)
            if self.on_model_loop() and asyncio.current_task() is not self.call_task:
                work.close()
                message = "sh() would block the event loop in this task; use `await ash(cmd)`"
                raise RuntimeError(message)
            return self.ran(cmd, cast("Result", wait_for(self.submit(work))))

        async def ash(cmd: str, timeout: float | None = None) -> Result:
            """`sh` for async code: `await ash(cmd)`."""
            work = command(checked(cmd), timeout, SINK.get() is not None)
            return self.ran(cmd, cast("Result", await asyncio.wrap_future(self.submit(work))))

        sh.__qualname__ = "sh"
        ash.__qualname__ = "ash"
        return {
            "sh": sh,
            "ash": ash,
            "bg": self.bg,
            "wait": self.wait,
            "as_json": as_json,
            "find_links": find_links,
            "find_forms": find_forms,
            "WORKSPACE": self.origin,
        }

    def bg(self, target: str | Coroutine[object, object, object]):
        """Start a shell command or a coroutine that keeps running after the call, and return its job."""
        directory = self.origin / "bg"
        if isinstance(target, str):
            job = Job(
                next(self.numbers),
                repr(cut(target)),
                directory,
                partial(detached, target),
                self.helper_loop,
                command=True,
            )
        elif inspect.iscoroutine(target):
            coroutine = cast("Coroutine[object, object, object]", target)
            job = Job(
                next(self.numbers),
                f"{coroutine.__qualname__}()",
                directory,
                lambda _logs: coroutine,
                self.loop,
                command=False,
            )
        else:
            hint = " Call it: bg(work())." if callable(target) else ""
            message = f"bg takes a shell command or a coroutine, not {type(target).__name__}.{hint}"
            raise TypeError(message)
        self.jobs.append(job)
        return job

    def wait(self, *jobs: Job, timeout: float | None = None, first: bool = False):
        """Block until the jobs finish, or the first of them with `first`, or `timeout` seconds pass.
        Without jobs, wait for every running job. Each reply reports the jobs that finished."""
        if self.on_model_loop():
            message = "wait() cannot run on the event loop, because jobs need it; use `await job`"
            raise RuntimeError(message)
        targets = jobs or tuple(job for job in self.jobs if not job.done)
        when = futures.FIRST_COMPLETED if first else futures.ALL_COMPLETED
        _ = futures.wait([job.future for job in targets], timeout, when)

    def notes(self):
        """The jobs line: each running job, and each finished one once. Names a blocked loop."""
        parts: list[str] = []
        for job in list(self.jobs):
            done = job.done
            if not done or not job.reported:
                parts.append(job.summary(done))
                job.reported = done
        blocked = monotonic() - self.beat
        if blocked > LAG_SECONDS:
            parts.append(f"the event loop has been blocked for {blocked:.0f} s by code that does not await")
        return "; ".join(newest(parts))

    def run(self, coroutine: Coroutine[object, object, object]):
        """Run a call's coroutine on the model loop and wait for it."""

        async def within():
            _ = CALL.set(self.call)
            self.call_task = asyncio.current_task()
            try:
                return await coroutine
            finally:
                self.call_task = None

        return wait_for(asyncio.run_coroutine_threadsafe(within(), self.loop))

    def footer(self):
        """The failed commands the reply did not show, so a failure never looks like an empty result."""
        unseen = [(cmd, result) for cmd, result in self.failures if not any(result is s for s in self.shown)]
        lines = [f"[sh {result.problem}: {cut(cmd)!r}]" for cmd, result in unseen[:SHOWN_FAILURES]]
        if len(unseen) > SHOWN_FAILURES:
            lines.append(f"[and {len(unseen) - SHOWN_FAILURES} more failed commands]")
        return "".join(f"{line}\n" for line in lines)

    def begin(self, number: int):
        self.call = number
        self.failures = []
        self.shown = []
        self.tree = None

    def close(self):
        for job in self.jobs:
            job.cancel()


def spin(loop: asyncio.AbstractEventLoop):
    """Run a loop for the whole task. Model code can stop it, or end it with SystemExit or
    KeyboardInterrupt from a task, which asyncio re-raises out of the loop; it starts again."""
    while not loop.is_closed():
        with suppress(BaseException):
            loop.run_forever()


def wait_for(future: Future[object]):
    """A timeout that interrupts the wait cancels the work at its next await."""
    try:
        return future.result()
    except BaseException:
        _ = future.cancel()
        raise


MACHINERY = (__file__, str(Path(asyncio.__file__).parent), str(Path(inspect.getfile(Future)).parent))
"""The kernel and the event loop plumbing between the model's code and the libraries it calls."""


class Trimmed(traceback.StackSummary):
    """A stack with runs of library frames left out, each replaced by one line."""

    def __init__(self, frames: list[traceback.FrameSummary], gaps: dict[int, int]):
        super().__init__(frames)
        self.gaps: dict[int, int] = gaps

    @override
    def format(self, **kwargs: bool) -> list[str]:
        lines: list[str] = []
        for index, frame in enumerate(self):
            if index in self.gaps:
                lines.append(f"  … {self.gaps[index]} library frames …\n")
            lines.append(self.format_frame_summary(frame, **kwargs))
        return lines


def trim(stack: traceback.StackSummary, *, outermost: bool):
    """Keep the model's frames and, of each run of library frames, the first and the last. The outermost
    exception starts at the model's code; one without model frames, such as a syntax error, keeps none."""
    frames = [frame for frame in stack if not frame.filename.startswith(MACHINERY)]
    if outermost:
        first = next((index for index, frame in enumerate(frames) if frame.filename == "<call>"), None)
        frames = [] if first is None else frames[first:]
    kept: list[traceback.FrameSummary] = []
    gaps: dict[int, int] = {}
    run: list[traceback.FrameSummary] = []
    for frame in [*frames, None]:
        if frame is not None and frame.filename != "<call>":
            run.append(frame)
            continue
        if len(run) > 2:
            kept.append(run[0])
            gaps[len(kept)] = len(run) - 2
            kept.append(run[-1])
        else:
            kept.extend(run)
        run = []
        if frame is not None:
            kept.append(frame)
    return Trimmed(kept, gaps)


def chain(error: traceback.TracebackException) -> Iterator[traceback.TracebackException]:
    seen: set[int] = set()
    queue = [error]
    while queue:
        current = queue.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        queue.extend(item for item in (current.__cause__, current.__context__) if item is not None)
        queue.extend(current.exceptions or ())


def format_error(error: BaseException):
    """The traceback the model sees: its own frames, the libraries it called in short, and every chained
    exception the same way."""
    summary = FORMAT_ERROR(error)
    for current in chain(summary):
        current.stack = trim(current.stack, outermost=current is summary)
    return "".join(summary.format())


def evaluate(code: ast.Module | ast.Expression, namespace: dict[str, object], runtime: Runtime):
    mode = "exec" if isinstance(code, ast.Module) else "eval"
    compiled = cast("CodeType", compile(code, "<call>", mode, flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT))
    value = cast("object", eval(compiled, namespace))  # noqa: S307 - the machine is the boundary.
    if compiled.co_flags & inspect.CO_COROUTINE:
        # Code with top-level await compiles to a coroutine, which runs on the loop.
        return runtime.run(cast("Coroutine[object, object, object]", value))
    return value


def results(value: object) -> list[Result]:
    """The Results a final expression shows: itself, or those in a list or tuple it is."""
    items = cast("tuple[object, ...]", value) if isinstance(value, list | tuple) else (value,)
    return [item for item in items if isinstance(item, Result)]


def display(value: object, runtime: Runtime):
    """Show a final expression's value. A Result shows its output; a coroutine gets a hint."""
    runtime.shown.extend(results(value))
    if isinstance(value, Result):
        text = value.display()
    elif inspect.iscoroutine(value):
        cast("Coroutine[object, object, object]", value).close()
        text = f"<coroutine {value.__qualname__}(), not started: await it, or pass it to bg()>"
    else:
        try:
            text = repr(value)
        except Exception as error:  # A model's repr may fail; the call must not.
            text = f"<repr failed: {type(error).__name__}: {error}>"
    if text:
        print(text)


def hint(error: BaseException, code: str):
    """A note for mistakes that plain Python habits cause."""
    if isinstance(error, SyntaxError) and any(line.lstrip()[:1] in ("!", "%") for line in code.splitlines()):
        error.add_note('Shell and magic lines are not Python; use sh(r"…").')
    obj = getattr(error, "obj", None) if isinstance(error, AttributeError) else None
    if inspect.iscoroutine(obj):
        error.add_note("This is a coroutine that was never run: await it first.")


def exit_status(error: SystemExit):
    code = cast("object", error.code)
    if code is None:
        return 0
    if isinstance(code, int):
        return code % 256
    try:
        report(f"{code}\n")
    except Exception:  # A model's object may fail to print.
        report("<exit message could not be printed>\n")
    return 1


def execute(code: str, namespace: dict[str, object], runtime: Runtime):
    status = 0
    try:
        tree = ast.parse(code, "<call>")
        runtime.tree = tree
        last = tree.body[-1] if tree.body else None
        if isinstance(last, ast.Expr):
            _ = tree.body.pop()
        _ = evaluate(ast.Module(tree.body, type_ignores=[]), namespace, runtime)
        if isinstance(last, ast.Expr):
            value = evaluate(ast.Expression(last.value), namespace, runtime)
            if value is not None:
                namespace["_"] = value
                display(value, runtime)
    except SystemExit as error:
        status = exit_status(error)
    except CallTimeout:
        raise
    except BaseException as error:
        hint(error, code)
        report(format_error(error))
        status = 1
    report(runtime.footer())
    return status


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
    # Model code can bind keys that are not strings, such as globals()[1].
    for name, value in list(cast("dict[object, object]", namespace).items()):
        if not isinstance(name, str) or name.startswith("_"):
            continue
        try:
            if isinstance(value, ModuleType):
                imported.append(name)
            else:
                defined.append(kind(name, value))
        except Exception:  # A model's object may fail any check.
            defined.append(name)
    parts = [
        f"{label}: {', '.join(newest(names))}"
        for label, names in (("defined", defined), ("imported", imported))
        if names
    ]
    return "; ".join(parts)


def rebuildable(node: ast.stmt):
    """Whether the same source always gives the same function. A decorator or a computed default can make a
    repeated definition do something new."""
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) or node.decorator_list:
        return False
    defaults = (*node.args.defaults, *node.args.kw_defaults)
    return all(default is None or isinstance(default, ast.Constant) for default in defaults)


def functions(tree: ast.Module | None):
    """The source of each top-level function, without comments and layout."""
    found: dict[str, str] = {}
    # Code nested too deeply to print is only left out.
    with suppress(RecursionError):
        for node in tree.body if tree else ():
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                _ = found.pop(node.name, None)
                if rebuildable(node):
                    found[node.name] = ast.unparse(node)
    return found


@dataclass(frozen=True, slots=True)
class Definition:
    source: str
    function: object


@final
class Reminders:
    """Notices a call that replaces a builtin helper or defines a function again that is still there."""

    def __init__(self, helpers: dict[str, object]):
        self.helpers = {
            name: " ".join((inspect.getdoc(helper) or "").split()).split(". ")[0].removesuffix(".")
            for name, helper in helpers.items()
            if callable(helper)
        }
        """What each helper does, from its docstring."""
        self.definitions: dict[str, Definition] = {}
        self.present: dict[str, str] = {}
        """Source of the functions that were still bound when the call started."""
        self.shadows: dict[str, object] = {}
        """The model's own values under helper names when the call started."""
        self.replaced = 0
        self.repeated = 0

    def begin(self, namespace: dict[str, object]):
        self.shadows = {name: namespace[name] for name in self.helpers if name in namespace}
        self.present = {
            name: definition.source
            for name, definition in self.definitions.items()
            if namespace.get(name) is definition.function
        }

    def end(self, namespace: dict[str, object], tree: ast.Module | None):
        """One line per kind of reminder the call earned. Reads what the call bound, so a call that failed
        or timed out counts up to that point."""
        replaced = [
            name
            for name in self.helpers
            if name in namespace
            and namespace[name] is not getattr(builtins, name, None)
            and (name not in self.shadows or namespace[name] is not self.shadows[name])
        ]
        repeated: list[str] = []
        for name, source in functions(tree).items():
            function = namespace.get(name)
            code = cast("object", getattr(function, "__code__", None))
            # The name may hold an earlier value when the call stopped before the definition.
            if name in self.helpers or not isinstance(code, CodeType) or code.co_filename != "<call>":
                continue
            earlier = self.definitions.get(name)
            if earlier is not None and earlier.function is function:
                continue
            if self.present.get(name) == source:
                repeated.append(name)
            self.definitions[name] = Definition(source, function)
        lines: list[str] = []
        if replaced and self.replaced < REMINDERS:
            self.replaced += 1
            described = "; ".join(f"{name}: {self.helpers[name]}" for name in replaced)
            lines.append(f"already a builtin helper, and del brings it back: {described}")
        if repeated and self.repeated < REMINDERS:
            self.repeated += 1
            names = ", ".join(newest(repeated))
            lines.append(f"still defined from an earlier call with the same code: {names}")
        return lines


def open_transcript(path: Path):
    """The call's output file, or None when it cannot be written, such as on a full disk. Saving is best
    effort: the call runs either way."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return path.open("wb", buffering=0)
    except OSError:
        return None


@dataclass(frozen=True, slots=True)
class Captured:
    status: int
    head: bytes
    tail: bytes
    cut: int
    """Bytes left out between head and tail."""
    saved: bool


def unstarted(error: BaseException):
    text = (
        f"The call could not start: {error}. The machine's process or file limit may be full; "
        "stop processes you no longer need.\n"
    )
    return Captured(1, text.encode(), b"", 0, False)


def capture(run: Callable[[], int], seconds: int, transcript: Path, watchdog: Watchdog, null: int):
    """Run one call, capturing its combined output and stopping it after `seconds`. `run` returns the exit
    status. Output written after the call returns is drained and dropped."""
    head = bytearray()
    tail = bytearray()
    total = 0
    saved = True
    lock = Lock()
    returned = False

    def drain(reader: int):
        nonlocal total, saved
        sink = open_transcript(transcript)
        saved = sink is not None
        while chunk := os.read(reader, 65536):
            with lock:
                keep = not returned
                if keep:
                    total += len(chunk)
                    head.extend(chunk[: max(OUTPUT_BYTES - len(head), 0)])
                    tail.extend(chunk[-TAIL_BYTES:])
                    del tail[:-TAIL_BYTES]
            if keep and sink is not None:
                try:
                    _ = sink.write(chunk)
                except OSError:
                    sink.close()
                    sink = None
                    saved = False
        if sink is not None:
            with suppress(OSError):
                sink.close()
        os.close(reader)

    try:
        before = snapshot()
        reader, writer = os.pipe()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return unstarted(error)
    thread = Thread(target=drain, args=(reader,), daemon=True)
    try:
        thread.start()
    except RuntimeError as error:
        os.close(reader)
        os.close(writer)
        return unstarted(error)
    # Redirect the descriptors so child processes and native writes are captured too.
    _ = os.dup2(writer, 1)
    _ = os.dup2(writer, 2)
    os.close(writer)
    status = 1
    expired = False
    watchdog.arm(seconds, before)
    try:
        try:
            try:
                status = run()
            finally:
                expired = watchdog.disarm()
        except CallTimeout:
            # Caught only here, so a stop that lands outside the model's code is caught too.
            pass
        if expired:
            report(watchdog.message)
            status = 1
    finally:
        _ = os.dup2(null, 1)
        _ = os.dup2(null, 2)
        # A process left running, such as a browser, holds the pipe open, so the end never comes.
        thread.join(LINGER_SECONDS)
        with lock:
            returned = True
            if total <= OUTPUT_BYTES:
                captured = Captured(status, bytes(head[:total]), b"", 0, saved)
            else:
                cut = total - HEAD_BYTES - TAIL_BYTES
                captured = Captured(status, bytes(head[:HEAD_BYTES]), bytes(tail), cut, saved)
    return captured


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


def text(data: bytes):
    # NUL reaches providers as is, and some reject it.
    return data.decode(errors="replace").replace("\x00", "\ufffd")


def ignore(_signum: int, _frame: FrameType | None):
    """A handler that does nothing. Unlike SIG_IGN, exec resets it, so commands still get the signal."""


def main():
    owner = os.getpid()
    with out_of_reach():
        requests = os.fdopen(os.dup(0), "rb")
        replies = os.fdopen(os.dup(1), "wb")
        null = os.open(os.devnull, os.O_RDWR)
        origin = Path.cwd()
        runtime = Runtime(origin, reap_orphans=prepare_linux())
    for descriptor in (0, 1, 2):
        _ = os.dup2(null, descriptor)
    # The controller stops the kernel with SIGKILL; a model's `pkill` or `kill` of its own listener must not.
    for number in (signal.SIGTERM, signal.SIGHUP):
        _ = signal.signal(number, ignore)
    streams = (Router(1, lambda: runtime.call), Router(2, lambda: runtime.call))
    # Python's exit() closes stdin before raising, which breaks a later input().
    installed = {**runtime.helpers(), "exit": sys.exit, "quit": sys.exit}
    namespace: dict[str, object] = {"__name__": "__main__"}
    reminders = Reminders(runtime.helpers())
    names = ""
    try:
        with requests, replies:
            for number, request in enumerate(requests, start=1):
                seconds, encoded = request.split(b" ", 1)
                code = base64.b64decode(encoded).decode()
                runtime.begin(number)
                # Each call starts with the kernel's streams and helpers, whatever earlier calls replaced.
                sys.stdout, sys.stderr = streams
                for name, value in installed.items():
                    setattr(builtins, name, value)
                reminders.begin(namespace)
                captured = capture(
                    partial(execute, code, namespace, runtime),
                    int(seconds),
                    call_file(origin, number),
                    runtime.watchdog,
                    null,
                )
                tree = runtime.tree
                runtime.begin(0)
                if os.getpid() != owner:
                    # A fork of the kernel returned from model code. Only the kernel answers.
                    os._exit(0)
                current = describe(namespace)
                reply = {
                    "call": number,
                    "status": captured.status,
                    "head": text(captured.head),
                    "tail": text(captured.tail),
                    "cut": captured.cut,
                    "saved": captured.saved,
                    "names": "" if current == names else current,
                    "reminders": reminders.end(namespace, tree),
                    "jobs": runtime.notes(),
                }
                names = current
                _ = replies.write(ENCODE(reply).encode("utf-8", "replace") + b"\n")
                replies.flush()
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
