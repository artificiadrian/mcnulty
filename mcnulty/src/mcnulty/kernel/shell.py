"""Runs bash commands for `sh`, `ash` and `bg`."""

import asyncio
import codecs
import os
import shlex
import shutil
import subprocess
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Concatenate, NoReturn, TypedDict, cast, final, override

from mcnulty.kernel.labels import cut, size
from mcnulty.kernel.processes import Process, kill_group
from mcnulty.kernel.streams import LINGER_SECONDS

CAPTURE_BYTES = 4 * 1024 * 1024
"""Per stream of an `sh` result and per job read, so a retained result cannot fill memory."""
ERROR_COMMAND_CHARACTERS = 200
ERROR_OUTPUT_CHARACTERS = 2000
ALWAYS = {
    "shell": "a command always runs in bash",
    "capture_output": "both streams are always captured",
    "text": "output is always text; for bytes, write to a file",
    "universal_newlines": "output is always text; for bytes, write to a file",
    "stdout": "both streams are always captured",
    "stderr": "both streams are always captured, and subprocess.STDOUT puts both into stdout",
    "executable": "a command always runs in bash",
}
"""What the helpers do anyway, by the `subprocess.run` argument that asks for it."""


class Habits(TypedDict, total=False):
    """Arguments of `subprocess.run` that the helpers take because they ask for what happens anyway. Only
    `stderr=subprocess.STDOUT` changes something."""

    shell: bool
    capture_output: bool
    text: bool
    universal_newlines: bool
    stdout: int | None
    stderr: int | None
    executable: str | os.PathLike[str] | None


def of_output[**P, T](method: Callable[Concatenate[str, P], T]):
    """A str method as a method of Result."""

    def call(self: Result, *args: P.args, **kwargs: P.kwargs):
        return method(self.output, *args, **kwargs)

    return call


@final
@dataclass(frozen=True, slots=True)
class Result:
    """What `sh`, `ash` and a job's `read` return. Each stream keeps at most CAPTURE_BYTES."""

    stdout: str
    stderr: str
    returncode: int | None
    """The child's exit status, negative for a signal as in subprocess. None while a job runs."""
    note: str = ""
    """Why the output is incomplete, such as a timeout. Empty when nothing went wrong."""
    ended: str = ""
    """How a job without an exit status ended, such as `returned 5`. Empty for all others."""

    @property
    def output(self):
        """Both streams."""
        return self.stdout + self.stderr

    @property
    def exit_code(self):
        return self.returncode

    def __bool__(self):
        # Without it, __len__ would make a silent command false.
        return True

    __len__ = of_output(str.__len__)
    __contains__ = of_output(str.__contains__)
    __getitem__ = of_output(str.__getitem__)

    def __iter__(self) -> NoReturn:
        # Lines or characters: a loop does not say which. Unset, __getitem__ would yield characters.
        message = "'Result' object is not iterable; use result.splitlines() for its lines"
        raise TypeError(message)

    def __await__(self):
        """`await sh(cmd)` is `sh(cmd)`: the command has already run."""
        return itself(self).__await__()

    count = of_output(str.count)
    endswith = of_output(str.endswith)
    find = of_output(str.find)
    index = of_output(str.index)
    lower = of_output(str.lower)
    lstrip = of_output(str.lstrip)
    partition = of_output(str.partition)
    removeprefix = of_output(str.removeprefix)
    removesuffix = of_output(str.removesuffix)
    replace = of_output(str.replace)
    rpartition = of_output(str.rpartition)
    rsplit = of_output(str.rsplit)
    rstrip = of_output(str.rstrip)
    split = of_output(str.split)
    splitlines = of_output(str.splitlines)
    startswith = of_output(str.startswith)
    strip = of_output(str.strip)
    upper = of_output(str.upper)

    @override
    def __str__(self):
        return self.output

    @override
    def __repr__(self):
        status = (self.ended or "running") if self.returncode is None else f"exit {self.returncode}"
        streams = f"{size(len(self.stdout.encode()))} stdout, {size(len(self.stderr.encode()))} stderr"
        note = f"; {self.note}" if self.note not in ("", status) else ""
        return f"<Result {status}, {streams}{note}>"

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


async def itself(result: Result):
    return result


@final
class CommandFailed(subprocess.CalledProcessError):
    """Raised for `check=True`. Its text has the end of the output, because a traceback shows nothing else."""

    def __init__(self, cmd: str, result: Result):
        super().__init__(cast("int", result.returncode), cmd, result.stdout, result.stderr)
        self.result = result

    @override
    def __str__(self):
        text = self.result.output.rstrip()
        end = text if len(text) <= ERROR_OUTPUT_CHARACTERS else "…" + text[-ERROR_OUTPUT_CHARACTERS:]
        head = f"{self.result.problem}: {cut(cast('str', self.cmd), ERROR_COMMAND_CHARACTERS)!r}"
        return f"{head}\n{end}" if end else head


@dataclass(frozen=True, slots=True)
class Decoded:
    text: str
    used: int
    """Bytes that became text. The start of a character whose end is still to come is left over."""
    replaced: int
    """Bytes that were not UTF-8."""


def decode(data: bytes, *, final: bool):
    """`final` when nothing follows, so an unfinished character is an error."""
    text, used = codecs.utf_8_decode(data, "replace", final)
    valid, _ = codecs.utf_8_decode(data, "ignore", final)
    return Decoded(text, used, used - len(valid.encode()))


def replaced(streams: Sequence[Decoded], exact: str):
    """The note about bytes that text cannot hold, if any. `exact` says how to get them."""
    count = sum(stream.replaced for stream in streams)
    return [f"replaced {count} byte{'' if count == 1 else 's'} that were not UTF-8; {exact}"] if count else []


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

    def decoded(self):
        # The limit can split a character.
        return decode(bytes(self.data), final=not self.cut)


type Command = str | Sequence[str | os.PathLike[str] | int | float]
"""A command for bash, or a program and its arguments."""


def as_command(cmd: object):
    """The command as bash reads it. A list gets quotes, so no argument is split or expanded."""
    text = cmd if isinstance(cmd, str) else None
    if type(cmd) in (list, tuple):
        arguments = cast("Sequence[object]", cmd)
        if arguments and all(isinstance(part, str | os.PathLike | int | float) for part in arguments):
            text = shlex.join(map(str, arguments))
    if text is None:
        message = f"expected a command string or a list of arguments, not {cmd!r}"
        raise TypeError(message)
    if "\0" in text:
        message = "the command holds a NUL byte, which bash cannot take; write it as \\0 in a raw string"
        raise ValueError(message)
    return text


def seconds(timeout: object):
    # A number stays as it is, because a stopped command's note shows it.
    if timeout is None or isinstance(timeout, int | float):
        return timeout
    try:
        return float(cast("str", timeout))
    except TypeError, ValueError:
        message = f"timeout takes seconds, such as 30, not {timeout!r}"
        raise TypeError(message) from None


def folder(cwd: object):
    """The absolute path of `cwd`, or of the interpreter's current directory for None."""
    if cwd is not None:
        if not isinstance(cwd, str | os.PathLike):
            message = f"cwd takes the path of a folder, not {cwd!r}"
            raise TypeError(message)
        cwd = os.fspath(cast("str | os.PathLike[str]", cwd))
        if not os.path.isdir(cwd):
            exists = os.path.exists(cwd)
            message = f"cwd={cwd!r} is not a folder" if exists else f"cwd: the folder {cwd!r} does not exist"
            raise NotADirectoryError(message) if exists else FileNotFoundError(message)
        if not os.access(cwd, os.X_OK):
            message = f"cwd: no permission to enter the folder {cwd!r}"
            raise PermissionError(message)
        if os.path.isabs(cwd):
            return cwd
    try:
        # Not normalized, because `..` after a symlink leads elsewhere.
        return os.path.join(os.getcwd(), cwd or "")
    except OSError:
        message = "the current folder no longer exists; go to another with os.chdir or pass an absolute cwd"
        raise FileNotFoundError(message) from None


def environment(env: object):
    """The interpreter's environment with the variables of `env` added."""
    if env is None:
        return dict(os.environ)
    if not isinstance(env, Mapping):
        message = f"env takes a dict of variables, such as {{'NAME': 'value'}}, not {env!r}"
        raise TypeError(message)
    added = cast("Mapping[object, object]", env)
    if wrong := [name for name in added if not isinstance(name, str) or not name or "=" in name]:
        message = f"env has names that are not valid for a variable: {', '.join(map(repr, wrong))}"
        raise TypeError(message)
    if unset := [str(name) for name, value in added.items() if value is None]:
        message = f"env has no value for {', '.join(unset)}, only None; use '' for an empty variable"
        raise TypeError(message)
    values = {
        str(name): os.fsdecode(value) if isinstance(value, bytes) else str(value)
        for name, value in added.items()
    }
    return {**os.environ, **values}


def as_input(given: object):
    if isinstance(given, Result):
        return given.stdout.encode()
    if isinstance(given, str):
        return given.encode()
    if given is None or isinstance(given, bytes):
        return given
    message = f"input takes text, bytes or a Result, not {type(given).__name__}"
    raise TypeError(message)


def bash():
    found = shutil.which("bash")
    if found is None:
        message = "bash is not available on this machine"
        raise FileNotFoundError(message)
    return found


def refused(helper: str, habits: Mapping[str, object]) -> Iterator[Exception]:
    for name, value in habits.items():
        match name:
            case "shell" | "capture_output" | "text" | "universal_newlines":
                fine = bool(value)
            case "stdout":
                fine = value in (None, subprocess.PIPE)
            case "stderr":
                fine = value in (None, subprocess.PIPE, subprocess.STDOUT)
            case "executable":
                fine = value is None or Path(str(value)).name == "bash"
            case _:
                yield TypeError(f"{helper}() got an unexpected keyword argument {name!r}; see help({helper})")
                continue
        if not fine:
            yield TypeError(f"{name}={value!r} is not supported: {ALWAYS[name]}")


@dataclass(frozen=True, slots=True)
class Start:
    """What a command starts with, all of it taken at the moment of the call. The command starts on another
    thread, and by then model code may have changed the interpreter's folder and environment."""

    cmd: str
    bash: str
    timeout: float | None
    cwd: str
    env: Mapping[str, str]
    given: bytes | None
    """What it reads from stdin. None closes stdin, so an interactive prompt gets end of input and exits."""
    joined: bool
    """Whether stderr goes into stdout."""


def prepare(
    helper: str,
    cmd: object,
    habits: Habits,
    *,
    timeout: object = None,
    cwd: object = None,
    env: object = None,
    given: object = None,
):
    """Check the arguments of a helper before anything starts. Raises one error that names every problem."""
    problems = list(refused(helper, cast("Mapping[str, object]", habits)))

    def checked[T](read: Callable[[object], T], value: object) -> T | None:
        try:
            return read(value)
        except (TypeError, ValueError, OSError) as error:
            problems.append(error)
            return None

    start = Start(
        cmd=checked(as_command, cmd) or "",
        bash=checked(lambda _: bash(), None) or "",
        timeout=checked(seconds, timeout),
        cwd=checked(folder, cwd) or "",
        env=checked(environment, env) or {},
        given=checked(as_input, given),
        joined=habits.get("stderr") == subprocess.STDOUT,
    )
    if len(problems) == 1:
        raise problems[0]
    if problems:
        listed = "".join(f"\n- {problem}" for problem in problems)
        message = f"{helper}() has {len(problems)} problems, so nothing ran:{listed}"
        raise TypeError(message)
    return start


async def feed(stdin: asyncio.StreamWriter | None, given: bytes | None):
    if stdin is None or given is None:
        return
    # A command may exit without reading all of it.
    with suppress(ConnectionError):
        stdin.write(given)
        await stdin.drain()
    stdin.close()


@final
class Shell:
    """Starts commands. Its coroutines run on the helper loop."""

    def __init__(self):
        self.job_groups: set[int] = set()
        """The groups of `bg` commands and of `ash` commands run by `bg` tasks. A call timeout spares their
        members, even orphans of a job that has exited. Changed only on the helper loop."""

    def forget_ended(self, table: dict[int, Process]):
        """Runs on the helper loop, the only place that adds groups, so none is added meanwhile."""
        self.job_groups.intersection_update(
            {process.group for process in table.values() if not process.zombie}
        )

    async def start(
        self, start: Start, stdout: BinaryIO | int, stderr: BinaryIO | int, *, in_job: bool, stdin: int
    ):
        """A fresh bash."""
        # The machine is the boundary.
        try:
            process = await asyncio.create_subprocess_exec(
                start.bash,
                "-c",
                start.cmd,
                stdin=stdin,
                stdout=stdout,
                stderr=subprocess.STDOUT if start.joined else stderr,
                cwd=start.cwd,
                env=start.env,
                start_new_session=True,
            )
        except (OSError, ValueError) as error:
            # Such as a command longer than the system allows. The traceback would show subprocess itself.
            message = f"bash could not start: {getattr(error, 'strerror', None) or error}"
            raise RuntimeError(message) from None
        if in_job:
            self.job_groups.add(process.pid)
        return process

    async def run(self, start: Start, *, in_job: bool) -> Result:
        """A command still running after its timeout is stopped with every process in its group."""
        pipe = asyncio.subprocess.PIPE
        stdin = asyncio.subprocess.DEVNULL if start.given is None else pipe
        process = await self.start(start, pipe, pipe, in_job=in_job, stdin=stdin)
        feeding = asyncio.ensure_future(feed(process.stdin, start.given))
        out, err = Kept(), Kept()
        detached = False

        async def read(stream: asyncio.StreamReader, into: Kept):
            while chunk := await stream.read(65536):
                if not detached:
                    into.add(chunk)

        readers = [
            asyncio.ensure_future(read(stream, into))
            for stream, into in ((process.stdout, out), (process.stderr, err))
            if stream is not None
        ]
        notes: list[str] = []
        try:
            try:
                async with asyncio.timeout(start.timeout):
                    _ = await process.wait()
            except TimeoutError:
                kill_group(process.pid)
                notes.append(f"stopped after {start.timeout} seconds")
                _ = await process.wait()
            _, pending = await asyncio.wait(readers, timeout=LINGER_SECONDS)
        except BaseException:
            # Cancelled by the caller's timeout or cancellation: the command goes with it.
            kill_group(process.pid)
            raise
        finally:
            _ = feeding.cancel()
        if pending:
            # The readers keep draining and drop what they read, so a lingering writer never blocks.
            detached = True
            notes.append("a process it started still writes; its later output is dropped, so use bg() for it")
        if out.cut or err.cut:
            notes.append(f"kept the first {CAPTURE_BYTES} bytes of each stream")
        stdout, stderr = out.decoded(), err.decoded()
        notes.extend(replaced((stdout, stderr), "for exact bytes, write to a file"))
        return Result(stdout.text, stderr.text, cast("int", process.returncode), "; ".join(notes))

    async def detached(self, start: Start, logs: tuple[BinaryIO, BinaryIO]) -> int:
        """A `bg` command, writing to the job's logs."""
        process = await self.start(start, *logs, in_job=True, stdin=asyncio.subprocess.DEVNULL)
        try:
            return await process.wait()
        except BaseException:
            kill_group(process.pid)
            raise
