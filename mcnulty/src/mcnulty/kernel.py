"""Run as the controller's child process on the machine's own Python, so it uses only the standard library.

Each request arrives on stdin as one line: the call's time limit in seconds, a space and the base64 code.
Each reply leaves on stdout: the exit status, the output up to the cap, and the names the namespace holds.
Every call's full output is kept in a file under the starting directory.

The namespace starts with helpers: `sh` runs a fresh bash, `bg` starts a process that outlives the call,
`http` is a shared HTTP client, `as_json`, `links` and `forms` parse text, and `WORKSPACE` is the starting
directory. The name list in each reply leaves them out until the model rebinds one.
"""

import base64
import codecs
import ctypes
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import traceback
from collections.abc import Callable, Collection, Sized
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from html.parser import HTMLParser
from pathlib import Path
from threading import Lock, Thread
from time import sleep
from types import FrameType, ModuleType
from typing import cast, final, override

LENGTH_BYTES = 2
HEADER_BYTES = 1 + 2 * LENGTH_BYTES  # Exit status, output length and state length.
OUTPUT_BYTES = 8 * 1024
"""Up to one byte more is sent, to show truncation, so OUTPUT_BYTES + 1 must fit in LENGTH_BYTES."""
LINGER_SECONDS = 1
STATE_CHARACTERS = 600
"""Per list of names. The oldest names give way first."""
CAPTURE_BYTES = 4 * 1024 * 1024
"""Per stream of an `sh` result and per `Proc.read`, so a retained result cannot fill memory."""
HTTP_SECONDS = 30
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


def stop_group(process: subprocess.Popen[bytes]):
    """SIGKILL the whole group, which a trap cannot block, then reap the leader."""
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    with suppress(ProcessLookupError):
        _ = process.wait()


def bash():
    found = shutil.which("bash")
    if found is None:
        message = "bash is not available on this machine"
        raise FileNotFoundError(message)
    return found


@dataclass(frozen=True, slots=True)
class Result:
    """What `sh` and `Proc.read` return. Each stream keeps at most CAPTURE_BYTES."""

    stdout: str
    stderr: str
    returncode: int | None
    """The child's exit status, negative for a signal as in subprocess. None while a `bg` process runs."""

    @override
    def __str__(self):
        return self.stdout + self.stderr


def write_all(descriptor: int, data: bytes):
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view) :]


@final
class Stream:
    """Drains one pipe on a thread, echoing to `echo` and keeping the first CAPTURE_BYTES. Once detached it
    keeps draining but drops the bytes, so a lingering writer never blocks and never reaches a later call."""

    def __init__(self, pipe: int, echo: int | None):
        self.kept = bytearray()
        self.cut = False
        self.detached = False
        self.lock = Lock()
        self.thread = Thread(target=self.drain, args=(pipe, echo), daemon=True)
        self.thread.start()

    def drain(self, pipe: int, echo: int | None):
        with suppress(OSError):
            while chunk := os.read(pipe, 65536):
                with self.lock:
                    if self.detached:
                        continue
                    if echo is not None:
                        write_all(echo, chunk)
                    room = CAPTURE_BYTES - len(self.kept)
                    self.cut = self.cut or len(chunk) > room
                    self.kept.extend(chunk[: max(room, 0)])
        os.close(pipe)

    def finish(self):
        """Wait briefly for writers the child left running, then stop listening. Returns the kept text."""
        self.thread.join(LINGER_SECONDS)
        with self.lock:
            self.detached = True
            return self.kept.decode(errors="replace")


def sh(cmd: str, timeout: float | None = None, echo: bool = True) -> Result:
    """Run `cmd` with a fresh bash in the interpreter's current directory and environment, and return its
    stdout, stderr and exit status. With `echo` the output also goes to the call's output as it arrives,
    with a note when the status is not zero. A command still running after `timeout` seconds is stopped
    with everything it started; the call goes on. Use `bg` for processes that should keep running."""
    out_reader, out_writer = os.pipe()
    err_reader, err_writer = os.pipe()
    try:
        # The machine is the boundary. stdin is closed, so an interactive prompt gets end of input and exits.
        process = subprocess.Popen(  # noqa: S603
            [bash(), "-c", cmd],
            stdin=subprocess.DEVNULL,
            stdout=out_writer,
            stderr=err_writer,
            start_new_session=True,
        )
    except BaseException:
        for descriptor in (out_reader, err_reader):
            os.close(descriptor)
        raise
    finally:
        os.close(out_writer)
        os.close(err_writer)
    HELPER_GROUPS.add(process.pid)
    out, err = Stream(out_reader, 1 if echo else None), Stream(err_reader, 2 if echo else None)
    stopped = False
    try:
        try:
            returncode = process.wait(timeout)
        except subprocess.TimeoutExpired:
            stop_group(process)
            returncode = process.returncode
            stopped = True
        stdout, stderr = out.finish(), err.finish()
    except BaseException:
        # The call's own timeout: stop this command's group and let the call end.
        stop_group(process)
        _ = out.finish(), err.finish()
        raise
    notes: list[str] = []
    if stopped:
        notes.append(f"[sh stopped after {timeout} seconds]")
    elif returncode:
        notes.append(f"[sh exit {returncode}]")
    if out.cut or err.cut:
        notes.append(f"[sh kept the first {CAPTURE_BYTES} bytes of each stream]")
    if notes and (echo or out.cut or err.cut):
        print(*notes, sep="\n", file=sys.stderr)
    return Result(stdout, stderr, returncode)


@final
class Proc:
    """A background process from `bg`. Its stdout and stderr go to files under WORKSPACE/bg. It outlives
    the call that started it, a later call's timeout spares it, and it stops when the task ends."""

    def __init__(self, number: int, command: str, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.number = number
        self.command = command
        self.stdout_path = directory / f"{number:04d}.out"
        self.stderr_path = directory / f"{number:04d}.err"
        with self.stdout_path.open("wb") as out, self.stderr_path.open("wb") as err:
            self.process = subprocess.Popen(  # noqa: S603 - the machine is the boundary.
                [bash(), "-c", command],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
        self.pid = self.process.pid
        HELPER_GROUPS.add(self.pid)
        BG_GROUPS.add(self.pid)
        self.offsets = [0, 0]
        self.decoders = [codecs.getincrementaldecoder("utf-8")(errors="replace") for _ in range(2)]

    def poll(self):
        """The exit status, or None while the process runs."""
        return self.process.poll()

    def read(self):
        """Output written since the last read, up to CAPTURE_BYTES per stream; the rest comes next time."""
        texts: list[str] = []
        for index, path in enumerate((self.stdout_path, self.stderr_path)):
            with path.open("rb") as stream:
                _ = stream.seek(self.offsets[index])
                data = stream.read(CAPTURE_BYTES)
            self.offsets[index] += len(data)
            texts.append(self.decoders[index].decode(data))
        return Result(texts[0], texts[1], self.poll())

    def wait(self, timeout: float | None = None):
        """The exit status, or None if the process still runs after `timeout` seconds."""
        try:
            return self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def kill(self):
        """Stop the process and everything it started. Returns the exit status."""
        stop_group(self.process)
        return self.process.returncode

    @override
    def __repr__(self):
        status = self.poll()
        state = "running" if status is None else f"exit {status}"
        return (
            f"<bg {self.number}, pid {self.pid}, {state}: {self.command!r}; "
            f"output in {self.stdout_path} and {self.stderr_path}>"
        )


@final
class LazyClient:
    """A shared httpx.Client that keeps cookies, made on first use so the interpreter starts without httpx.
    It skips certificate checks, because targets often use self-signed certificates."""

    def __init__(self):
        self.client: object = None

    def __getattr__(self, name: str) -> object:
        if self.client is None:
            client = cast("Callable[..., object]", importlib.import_module("httpx").Client)
            self.client = client(verify=False, timeout=HTTP_SECONDS)
        return cast("object", getattr(self.client, name))

    @override
    def __repr__(self):
        return "<http: a shared httpx.Client that keeps cookies>"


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


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.forms: list[dict[str, object]] = []
        self.fields: dict[str, str] | None = None

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        found = {name: value or "" for name, value in attrs}
        for attribute in ("href", "src", "action"):
            if found.get(attribute):
                self.links.append(found[attribute])
        if tag == "form":
            self.fields = {}
            form: dict[str, object] = {
                "action": found.get("action", ""),
                "method": found.get("method", "get").lower(),
                "fields": self.fields,
            }
            self.forms.append(form)
        elif tag in ("input", "select", "textarea", "button") and self.fields is not None and "name" in found:
            _ = self.fields.setdefault(found["name"], found.get("value", ""))

    @override
    def handle_endtag(self, tag: str):
        if tag == "form":
            self.fields = None


def parse_page(value: object):
    parser = PageParser()
    parser.feed(text_of(value))
    parser.close()
    return parser


def links(value: object) -> list[str]:
    """Every href, src and form action in an HTML page, in page order and as written."""
    return parse_page(value).links


def forms(value: object) -> list[dict[str, object]]:
    """Each form in an HTML page: its action, lowercase method and fields with their initial values."""
    return parse_page(value).forms


def helpers(origin: Path, jobs: list[Proc]) -> dict[str, object]:
    def bg(cmd: str) -> Proc:
        """Start `cmd` with a fresh bash in the current directory and return at once. Its output goes to
        files under WORKSPACE/bg; read it with `.read()`, and use `.poll()`, `.wait()` and `.kill()`."""
        job = Proc(len(jobs) + 1, cmd, origin / "bg")
        jobs.append(job)
        print(job)
        return job

    return {
        "sh": sh,
        "bg": bg,
        "http": LazyClient(),
        "as_json": as_json,
        "links": links,
        "forms": forms,
        "WORKSPACE": origin,
    }


def execute(code: str, namespace: dict[str, object]):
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
    except CallTimeout:
        raise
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


def describe(namespace: dict[str, object], builtin: dict[str, object]):
    """The names the model's code bound, oldest first, so each reply shows what persists. Helpers the model
    has not rebound are left out."""
    defined: list[str] = []
    imported: list[str] = []
    # Model code can bind keys that are not strings, such as globals()[1].
    for name, value in list(cast("dict[object, object]", namespace).items()):
        if not isinstance(name, str) or name.startswith("_") or (name in builtin and builtin[name] is value):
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


def open_transcript(path: Path):
    """The call's output file, or None when it cannot be written, such as on a full disk. Saving is best
    effort: the call runs either way."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return path.open("wb", buffering=0)
    except OSError:
        return None


def capture(run: Callable[[], int], state: Callable[[], bytes], seconds: int, transcript: Path):
    """Run one call, capturing its combined output and stopping it after `seconds`. `run` returns the exit
    status; `state` describes what persists afterwards."""
    reader, writer = os.pipe()
    output = bytearray()
    lock = Lock()
    returned = False

    def drain():
        # Keep draining after the reply cap, after the call and after a failed save, so no writer blocks on
        # a full pipe. Only bytes from before the call returns are kept; the rest is discarded.
        sink = open_transcript(transcript)
        while chunk := os.read(reader, 65536):
            with lock:
                keep = not returned
                if keep:
                    room = OUTPUT_BYTES + 1 - len(output)
                    if room > 0:
                        output.extend(chunk[:room])
            if keep and sink is not None:
                try:
                    _ = sink.write(chunk)
                except OSError:
                    sink.close()
                    sink = None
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
    jobs: list[Proc] = []
    builtin = helpers(origin, jobs)
    namespace: dict[str, object] = {"__name__": "__main__", **builtin}
    try:
        with requests, replies:
            for number, request in enumerate(requests, start=1):
                seconds, encoded = request.split(b" ", 1)
                code = base64.b64decode(encoded).decode()
                transcript = origin / "calls" / f"{number:04d}.out"
                run = partial(execute, code, namespace)
                reply = capture(run, partial(describe, namespace, builtin), int(seconds), transcript)
                _ = replies.write(reply)
                replies.flush()
    finally:
        for job in jobs:
            _ = job.kill()


if __name__ == "__main__":
    main()
