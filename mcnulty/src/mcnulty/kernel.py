"""Run as the controller's child process on the machine's own Python, so it uses only the standard library.

Each request arrives on stdin as one line: the call's time limit in seconds, a space and the base64 code.
Each reply leaves on stdout as one JSON line: the call's number and exit status, the start and end of its
output with the number of bytes cut between them, the names the namespace holds and the state of
background jobs. Every call's full output is kept in a file under the starting directory.

Two asyncio event loops run on their own threads for the whole task. The model loop runs top-level `await`
and `bg` tasks, which keep running between calls. The helper loop runs every command and web request, for
the blocking helpers and their async forms alike; model code never runs on it, so a task that blocks the
model loop cannot stall them. The helpers are builtins, so a model's own name only shadows one and `del`
brings it back.
"""

import ast
import asyncio
import base64
import builtins
import codecs
import ctypes
import importlib
import inspect
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import traceback
from collections.abc import Callable, Collection, Coroutine, Generator, Sized
from concurrent.futures import Future
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from html.parser import HTMLParser
from itertools import pairwise
from pathlib import Path
from threading import Lock, Thread
from time import monotonic, sleep
from types import CodeType, FrameType, ModuleType, TracebackType
from typing import BinaryIO, Protocol, cast, final, override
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
HTTP_SECONDS = 30
POLL_SECONDS = 0.05
BEAT_SECONDS = 0.5
LAG_SECONDS = 2
"""A loop silent this long is blocked by code that does not await, and the reply says so."""
LABEL_CHARACTERS = 40
CONTAINERS = (list, tuple, dict, set, frozenset)
# Linux prctl operation. Orphans of this process are reparented here instead of to init.
PR_SET_CHILD_SUBREAPER = 36
HELPER_NAMES = (
    "sh", "ash", "bg", "wait", "web", "aweb", "as_json", "find_links", "find_forms", "WORKSPACE",
)  # fmt: skip
"""The builtins the kernel installs. The tool description must name each one."""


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


@dataclass(frozen=True, slots=True)
class Process:
    parent: int
    group: int
    zombie: bool


HELPER_GROUPS: set[int] = set()
"""Process groups that `sh` and `bg` started. Each leader's pid is its group's id."""
BG_GROUPS: set[int] = set()
"""The groups of `bg` jobs. A call timeout spares their members, even orphans of a job that has exited."""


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


def reap(table: dict[int, Process]):
    """Collect exited orphans this process adopted from `sh` and `bg` groups. Their leaders are the only
    members it started, so no Popen waits for the others. Unreaped, they fill the container's pid limit."""
    me = os.getpid()
    for pid, process in table.items():
        if (
            process.zombie
            and process.parent == me
            and process.group in HELPER_GROUPS
            and pid != process.group
        ):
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
    jobs with everything they start."""
    for _ in range(5):
        table = processes()
        spared = before.groups | BG_GROUPS
        keep = before.existing | {pid for pid, process in table.items() if process.group in spared}
        started = below(table, os.getpid(), keep)
        if not started:
            return
        for pid in started:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        sleep(0.05)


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


def in_async():
    try:
        _ = asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def write_all(descriptor: int, data: bytes):
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view) :]


SINK: ContextVar[tuple[BinaryIO, BinaryIO] | None] = ContextVar("sink", default=None)
"""A `bg` task's log files. Its prints go there instead of into whichever call is current."""
IN_JOB: ContextVar[bool] = ContextVar("in_job", default=False)
"""True inside a `bg` task, whose commands a call timeout spares like the task. Read where the helper is
called, since the command itself runs on the helper loop."""


@final
class Router(io.TextIOBase):
    """sys.stdout or sys.stderr. A `bg` task's writes go to its log, all others to the descriptor, which the
    current call captures. A task's native writes to the descriptor bypass this."""

    encoding = "utf-8"

    def __init__(self, descriptor: int):
        super().__init__()
        self.descriptor = descriptor

    @override
    def write(self, s: str, /) -> int:
        data = s.encode("utf-8", "backslashreplace")
        sink = SINK.get()
        if sink is None:
            write_all(self.descriptor, data)
        else:
            # A log that is closed or full loses the text, never the task.
            with suppress(OSError, ValueError):
                _ = sink[self.descriptor - 1].write(data)
        return len(s)

    @override
    def fileno(self):
        return self.descriptor

    @override
    def writable(self):
        return True


def size(count: int):
    for unit in ("B", "KB", "MB"):
        if count < 1024 or unit == "MB":
            return f"{count} {unit}" if unit == "B" else f"{count / 1024:.0f} {unit}"
        count //= 1024
    return f"{count} GB"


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

    def display(self):
        """The output as a final expression shows it, with a note when the status is not zero."""
        notes = [self.note] if self.note else []
        if self.returncode:
            notes.append(f"exit {self.returncode}")
        text = self.stdout + self.stderr
        if notes:
            text += ("" if not text or text.endswith("\n") else "\n") + f"[sh {'; '.join(notes)}]"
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


LINGERING = "a process it started still writes; its later output is dropped, so use bg() for it"


def finish(out: Kept, err: Kept, returncode: int, notes: list[str]):
    if out.cut or err.cut:
        notes.append(f"kept the first {CAPTURE_BYTES} bytes of each stream")
    return Result(out.text(), err.text(), returncode, "; ".join(notes))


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
    HELPER_GROUPS.add(process.pid)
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
        notes.append(LINGERING)
    return finish(out, err, cast("int", process.returncode), notes)


class Job:
    """A `bg` job: a shell command or a coroutine that keeps running between calls. Its stdout and stderr
    go to files under WORKSPACE/bg, and each reply reports it while it runs and once when it ends."""

    def __init__(self, number: int, label: str, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.number: int = number
        self.label: str = label
        self.paths: tuple[Path, Path] = (directory / f"{number:04d}.out", directory / f"{number:04d}.err")
        self.offsets: list[int] = [0, 0]
        self.decoders: list[codecs.IncrementalDecoder] = [
            codecs.getincrementaldecoder("utf-8")(errors="replace") for _ in range(2)
        ]
        self.started: float = monotonic()
        self.reported: bool = False

    @property
    def done(self) -> bool:
        raise NotImplementedError

    def status(self) -> str:
        """How it ended, such as `exit 0` or `failed: ValueError: x`. Only called when done."""
        raise NotImplementedError

    def returncode(self) -> int | None:
        return None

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
        return Result(texts[0], texts[1], self.returncode())

    def unread(self):
        total = 0
        for path, offset in zip(self.paths, self.offsets, strict=True):
            with suppress(OSError):
                total += max(0, path.stat().st_size - offset)
        return total

    def summary(self):
        state = self.status() if self.done else f"running for {age(monotonic() - self.started)}"
        unread = self.unread()
        return f"{self.number} {self.label} {state}" + (f", {size(unread)} unread" if unread else "")

    @override
    def __repr__(self):
        name = self.paths[0].stem
        return f"<bg {self.summary()}; output in WORKSPACE/bg/{name}.out and .err>"


def age(seconds: float):
    if seconds < 120:
        return f"{seconds:.0f} s"
    return f"{seconds / 60:.0f} min"


@final
class ProcessJob(Job):
    def __init__(self, number: int, command: str, directory: Path):
        cut = command if len(command) <= LABEL_CHARACTERS else command[: LABEL_CHARACTERS - 1] + "…"
        super().__init__(number, repr(cut), directory)
        with self.paths[0].open("wb") as out, self.paths[1].open("wb") as err:
            self.process: subprocess.Popen[bytes] = subprocess.Popen(  # noqa: S603 - the machine is the boundary.
                [bash(), "-c", command],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
        self.pid: int = self.process.pid
        HELPER_GROUPS.add(self.pid)
        BG_GROUPS.add(self.pid)

    @property
    @override
    def done(self):
        return self.process.poll() is not None

    @override
    def status(self):
        return f"exit {self.process.returncode}"

    @override
    def returncode(self):
        return self.process.poll()

    def result(self):
        """The exit status. Raises while the job runs."""
        if not self.done:
            message = f"bg {self.number} is still running; wait({self.label!r} job) or check .done"
            raise RuntimeError(message)
        return self.process.returncode

    def cancel(self):
        """Stop the process and every process in its group."""
        kill_group(self.pid)
        with suppress(ProcessLookupError):
            _ = self.process.wait()

    def __await__(self) -> Generator[object, None, int]:
        return self.finished().__await__()

    async def finished(self):
        while self.process.poll() is None:
            await asyncio.sleep(POLL_SECONDS)
        return self.process.returncode


@final
class TaskJob(Job):
    def __init__(
        self,
        number: int,
        coroutine: Coroutine[object, object, object],
        directory: Path,
        loop: asyncio.AbstractEventLoop,
    ):
        super().__init__(number, f"{coroutine.__qualname__}()", directory)
        self.logs: tuple[BinaryIO, BinaryIO] = (
            self.paths[0].open("wb", buffering=0),
            self.paths[1].open("wb", buffering=0),
        )
        self.future: Future[object] = asyncio.run_coroutine_threadsafe(self.run(coroutine), loop)
        self.future.add_done_callback(self.close)

    async def run(self, coroutine: Coroutine[object, object, object]):
        _ = SINK.set(self.logs)
        _ = IN_JOB.set(True)
        return await coroutine

    def close(self, future: Future[object]):
        if not future.cancelled() and (error := future.exception()) is not None:
            text = "".join(traceback.format_exception(model_frames(error)))
            with suppress(OSError, ValueError):
                _ = self.logs[1].write(text.encode("utf-8", "backslashreplace"))
        for log in self.logs:
            with suppress(OSError):
                log.close()

    @property
    @override
    def done(self):
        return self.future.done()

    @override
    def status(self):
        if self.future.cancelled():
            return "cancelled"
        error = self.future.exception()
        if error is not None:
            return f"failed: {type(error).__name__}: {error}"[:120]
        return f"returned {short(self.future.result())}"

    def result(self):
        """The coroutine's return value. Re-raises its error. Raises while the job runs."""
        if not self.done:
            message = f"bg {self.number} is still running; wait() for it or check .done"
            raise RuntimeError(message)
        return self.future.result()

    def cancel(self):
        """Cancel the task at its next await."""
        _ = self.future.cancel()

    def __await__(self) -> Generator[object, None, object]:
        return asyncio.wrap_future(self.future).__await__()


def short(value: object):
    try:
        text = repr(value)
    except Exception as error:  # Any repr may fail, and the summary must not.
        text = f"<repr failed: {type(error).__name__}>"
    return text if len(text) <= LABEL_CHARACTERS else text[: LABEL_CHARACTERS - 1] + "…"


class Client(Protocol):
    is_closed: bool


@final
class WebClient:
    """The one httpx.AsyncClient behind `web` and `aweb`, used only on the helper loop. It is made on first
    use, so the interpreter starts without httpx, and made again if the model closes it. It keeps cookies,
    skips certificate checks, because targets often use self-signed certificates, and does not follow
    redirects, so the model sees each one."""

    def __init__(self):
        self.lock = Lock()
        self.made: Client | None = None

    def get(self) -> Client:
        with self.lock:
            if self.made is None or self.made.is_closed:
                make = cast("Callable[..., Client]", importlib.import_module("httpx").AsyncClient)
                self.made = make(verify=False, timeout=HTTP_SECONDS)
            return self.made


@final
class Web:
    """`web` or `aweb`: the shared client's attributes, with each async method run on the helper loop.
    `web` blocks until the result is there; `aweb` returns a coroutine to await."""

    def __init__(self, client: WebClient, runtime: Runtime, name: str):
        object.__setattr__(self, "parts", (client, runtime, name))

    def __getattr__(self, attribute: str) -> object:
        client, runtime, name = cast("tuple[WebClient, Runtime, str]", object.__getattribute__(self, "parts"))
        if attribute == "stream":
            message = f"{name}.stream() is not available; read whole responses, or stream with sh('curl …')"
            raise AttributeError(message)
        blocking = name == "web"
        method = "aclose" if blocking and attribute == "close" else attribute
        value = cast("object", getattr(client.get(), method))
        if not inspect.iscoroutinefunction(value):
            return value
        work = cast("Callable[..., Coroutine[object, object, object]]", value)
        if blocking:

            def call(*args: object, **kwargs: object):
                return runtime.block(
                    work,
                    f"web.{attribute}() would block the event loop; use `await aweb.{attribute}(…)`",
                    *args,
                    **kwargs,
                )

            return call

        async def bridged(*args: object, **kwargs: object):
            return await asyncio.wrap_future(runtime.submit(work(*args, **kwargs)))

        bridged.__qualname__ = f"aweb.{attribute}"
        return bridged

    @override
    def __setattr__(self, attribute: str, value: object):
        client = cast("WebClient", object.__getattribute__(self, "parts")[0])
        setattr(client.get(), attribute, value)

    @override
    def __repr__(self):
        name = cast("str", object.__getattribute__(self, "parts")[2])
        use = "waits for each request" if name == "web" else "await its methods"
        return f"<{name}: shared httpx client with cookies; {use}>"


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
            if kind not in ("checkbox", "radio") or "checked" in found:
                _ = self.fields.setdefault(name, found.get("value", "on" if kind != "text" else ""))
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
class Runtime:
    """The interpreter's long-lived state: the two event loop threads, the jobs and the helpers."""

    def __init__(self, origin: Path):
        self.origin = origin
        self.jobs: list[ProcessJob | TaskJob] = []
        self.loop = asyncio.new_event_loop()
        """The model loop: top-level await and `bg` tasks."""
        self.helper_loop = asyncio.new_event_loop()
        """Commands and web requests. Model code never runs here."""
        self.beat = monotonic()
        for loop in (self.loop, self.helper_loop):
            Thread(target=loop.run_forever, daemon=True).start()
        _ = self.loop.call_soon_threadsafe(self.heartbeat)

    def heartbeat(self):
        self.beat = monotonic()
        _ = self.loop.call_later(BEAT_SECONDS, self.heartbeat)

    def bg(self, target: str | Coroutine[object, object, object]):
        """Start a shell command or a coroutine that keeps running after the call, and return its job."""
        number = len(self.jobs) + 1
        if isinstance(target, str):
            job = ProcessJob(number, target, self.origin / "bg")
        elif inspect.iscoroutine(target):
            job = TaskJob(
                number, cast("Coroutine[object, object, object]", target), self.origin / "bg", self.loop
            )
        else:
            hint = " Call it: bg(work())." if callable(target) else ""
            message = f"bg takes a shell command or a coroutine, not {type(target).__name__}.{hint}"
            raise TypeError(message)
        self.jobs.append(job)
        return job

    def wait(self, *jobs: ProcessJob | TaskJob, timeout: float | None = None, first: bool = False):
        """Block until the jobs finish, or the first of them with `first`, or `timeout` seconds pass.
        Without jobs, wait for every running job. Returns the jobs."""
        if in_async():
            message = "wait() would block the event loop; use `await job` in async code"
            raise RuntimeError(message)
        targets = list(jobs) or [job for job in self.jobs if not job.done]
        deadline = None if timeout is None else monotonic() + timeout
        while targets:
            finished = sum(job.done for job in targets)
            if finished == len(targets) or (first and finished):
                break
            if deadline is not None and monotonic() >= deadline:
                break
            sleep(POLL_SECONDS)
        return targets

    def submit(self, work: Coroutine[object, object, object]) -> Future[object]:
        return asyncio.run_coroutine_threadsafe(work, self.helper_loop)

    def block[**P](
        self,
        work: Callable[P, Coroutine[object, object, object]],
        hint: str,
        *args: P.args,
        **kwargs: P.kwargs,
    ):
        """Run a helper's work on the helper loop and wait for it. A timeout cancels the work."""
        if in_async():
            raise RuntimeError(hint)
        return wait_for(self.submit(work(*args, **kwargs)))

    def helpers(self):
        def sh(cmd: str, timeout: float | None = None) -> Result:
            """Run `cmd` with a fresh bash in the interpreter's current directory and environment, and return
            its stdout, stderr and exit status. A command still running after `timeout` seconds is stopped
            with every process in its group; the call goes on."""
            hint = "sh() would block the event loop; use `await ash(cmd)` in async code"
            return cast("Result", self.block(command, hint, cmd, timeout, IN_JOB.get()))

        async def ash(cmd: str, timeout: float | None = None) -> Result:
            """`sh` for async code: `await ash(cmd)`."""
            work = command(cmd, timeout, IN_JOB.get())
            return cast("Result", await asyncio.wrap_future(self.submit(work)))

        client = WebClient()
        found: dict[str, object] = {
            "sh": sh,
            "ash": ash,
            "bg": self.bg,
            "wait": self.wait,
            "web": Web(client, self, "web"),
            "aweb": Web(client, self, "aweb"),
            "as_json": as_json,
            "find_links": find_links,
            "find_forms": find_forms,
            "WORKSPACE": self.origin,
        }
        if tuple(found) != HELPER_NAMES:
            message = f"helpers {tuple(found)} differ from HELPER_NAMES"
            raise RuntimeError(message)
        return found

    def notes(self):
        """The jobs line: each running job, and each finished one once. Names a blocked loop."""
        parts: list[str] = []
        for job in self.jobs:
            if not job.done or not job.reported:
                parts.append(job.summary())
                job.reported = job.done
        blocked = monotonic() - self.beat
        if blocked > LAG_SECONDS:
            parts.append(f"the event loop has been blocked for {blocked:.0f} s by code that does not await")
        return "; ".join(newest(parts))

    def run(self, coroutine: Coroutine[object, object, object]):
        """Run a call's coroutine on the model loop and wait for it."""
        return wait_for(asyncio.run_coroutine_threadsafe(coroutine, self.loop))

    def close(self):
        for job in self.jobs:
            job.cancel()


def wait_for(future: Future[object]):
    """A timeout that interrupts the wait cancels the work at its next await."""
    try:
        return future.result()
    except BaseException:
        _ = future.cancel()
        raise


TOP_LEVEL_AWAIT = ast.PyCF_ALLOW_TOP_LEVEL_AWAIT


MACHINERY = (__file__, str(Path(asyncio.__file__).parent), str(Path(inspect.getfile(Future)).parent))
"""The kernel and the event loop plumbing between the model's code and the libraries it calls."""


def model_frames(error: BaseException):
    """Keep the model's frames and the libraries it called, without the kernel and the loop plumbing, so the
    traceback shows only what the model can act on."""
    kept: list[TracebackType] = []
    frame = error.__traceback__
    started = False
    while frame is not None:
        name = frame.tb_frame.f_code.co_filename
        started = started or name == "<call>"
        if started and not name.startswith(MACHINERY):
            kept.append(frame)
        frame = frame.tb_next
    if not kept:
        return error.with_traceback(None)
    for current, following in pairwise(kept):
        current.tb_next = following
    kept[-1].tb_next = None
    return error.with_traceback(kept[0])


def evaluate(code: ast.Module | ast.Expression, namespace: dict[str, object], runtime: Runtime):
    mode = "exec" if isinstance(code, ast.Module) else "eval"
    compiled = cast("CodeType", compile(code, "<call>", mode, flags=TOP_LEVEL_AWAIT))
    value = cast("object", eval(compiled, namespace))  # noqa: S307 - the machine is the boundary.
    if compiled.co_flags & inspect.CO_COROUTINE:
        # Code with top-level await compiles to a coroutine, which runs on the loop.
        return runtime.run(cast("Coroutine[object, object, object]", value))
    return value


def display(value: object):
    """Show a final expression's value. A Result shows its output; a coroutine gets a hint."""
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


def execute(code: str, namespace: dict[str, object], runtime: Runtime):
    try:
        tree = ast.parse(code, "<call>")
        last = tree.body[-1] if tree.body else None
        if isinstance(last, ast.Expr):
            _ = tree.body.pop()
        _ = evaluate(ast.Module(tree.body, type_ignores=[]), namespace, runtime)
        if isinstance(last, ast.Expr):
            value = evaluate(ast.Expression(last.value), namespace, runtime)
            if value is not None:
                namespace["_"] = value
                display(value)
    except SystemExit as error:
        if error.code is None:
            return 0
        if isinstance(error.code, int):
            return error.code % 256
        print(error.code, file=sys.stderr)
        return 1
    except CallTimeout:
        raise
    except BaseException as error:
        traceback.print_exception(model_frames(error))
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


def capture(run: Callable[[], int], seconds: int, transcript: Path):
    """Run one call, capturing its combined output and stopping it after `seconds`. `run` returns the exit
    status."""
    reader, writer = os.pipe()
    head = bytearray()
    tail = bytearray()
    total = 0
    saved = True
    lock = Lock()
    returned = False

    def drain():
        # Keep draining after the call and after a failed save, so no writer blocks on a full pipe. Only
        # bytes from before the call returns are kept; the rest is discarded.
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

    def stop(_signum: int, _frame: FrameType | None):
        message = (
            f"The call was stopped after {seconds} seconds. Earlier assignments are kept. "
            "Processes started by this call were stopped, except bg jobs."
        )
        # Stop children before raising, so threads blocked on them return and the call can end.
        try:
            stop_new_children(before)
        finally:
            raise CallTimeout(message)

    thread = Thread(target=drain, daemon=True)
    thread.start()
    # Redirect the descriptors so child processes and native writes are captured too.
    _ = os.dup2(writer, 1)
    _ = os.dup2(writer, 2)
    os.close(writer)
    _ = signal.signal(signal.SIGALRM, stop)
    before = snapshot()
    status = 1
    _ = signal.alarm(seconds)
    try:
        try:
            status = run()
        finally:
            _ = signal.alarm(0)
    except CallTimeout as error:
        # The only place a timeout is handled, so one that lands outside the model's code is caught too.
        print(error, file=sys.stderr)
        status = 1
    finally:
        _ = os.dup2(0, 1)
        _ = os.dup2(0, 2)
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


def main():
    # Keep the protocol on private descriptors, which child processes do not inherit.
    requests = os.fdopen(os.dup(0), "rb")
    replies = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_RDWR)
    for descriptor in (0, 1, 2):
        _ = os.dup2(null, descriptor)
    os.close(null)
    sys.stdout, sys.stderr = Router(1), Router(2)
    adopt_orphans()
    origin = Path.cwd()
    runtime = Runtime(origin)
    for name, value in runtime.helpers().items():
        setattr(builtins, name, value)
    namespace: dict[str, object] = {"__name__": "__main__"}
    try:
        with requests, replies:
            for number, request in enumerate(requests, start=1):
                seconds, encoded = request.split(b" ", 1)
                code = base64.b64decode(encoded).decode()
                transcript = origin / "calls" / f"{number:04d}.out"
                captured = capture(partial(execute, code, namespace, runtime), int(seconds), transcript)
                reply = {
                    "call": number,
                    "status": captured.status,
                    "head": captured.head.decode(errors="replace"),
                    "tail": captured.tail.decode(errors="replace"),
                    "cut": captured.cut,
                    "saved": captured.saved,
                    "names": describe(namespace),
                    "jobs": runtime.notes(),
                }
                _ = replies.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
                replies.flush()
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
