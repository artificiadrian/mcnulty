"""Runs bash commands for `sh`, `ash` and `bg`."""

import asyncio
import os
import shlex
import shutil
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, cast, final, override

from mcnulty.kernel.labels import size
from mcnulty.kernel.processes import Process, kill_group
from mcnulty.kernel.streams import LINGER_SECONDS

CAPTURE_BYTES = 4 * 1024 * 1024
"""Per stream of an `sh` result and per job read, so a retained result cannot fill memory."""


@dataclass(frozen=True, slots=True)
class Result:
    """What `sh`, `ash` and a job's `read` return. Each stream keeps at most CAPTURE_BYTES."""

    stdout: str
    stderr: str
    returncode: int | None
    """The child's exit status, negative for a signal as in subprocess. None while a job runs."""
    note: str = ""
    """Why the output is incomplete, such as a timeout. Empty when nothing went wrong."""

    @property
    def output(self):
        """Both streams."""
        return self.stdout + self.stderr

    @override
    def __str__(self):
        return self.output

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


type Command = str | Sequence[str | os.PathLike[str] | int | float]
"""A command for bash, or a program and its arguments."""


def command(cmd: Command):
    """The command as bash reads it. A list gets quotes, so no argument is split or expanded."""
    if isinstance(cmd, str):
        return cmd
    kind = type(cast("object", cmd))
    if kind in (list, tuple):
        arguments = cast("Sequence[object]", cmd)
        if arguments and all(isinstance(part, str | os.PathLike | int | float) for part in arguments):
            return shlex.join(map(str, arguments))
    message = f"expected a command string or a list of arguments, not {cmd!r}"
    raise TypeError(message)


def seconds(timeout: float | str | None):
    try:
        # A number stays as it is, because a stopped command's note shows it.
        return timeout if timeout is None or isinstance(timeout, int | float) else float(timeout)
    except (TypeError, ValueError) as error:
        message = f"timeout takes seconds, such as 30, not {timeout!r}"
        raise TypeError(message) from error


@dataclass(frozen=True, slots=True)
class Place:
    """Where a command runs."""

    cwd: str | Path | None = None
    """None for the interpreter's current directory."""
    env: Mapping[str, object] | None = None
    """Variables added to the interpreter's environment."""

    @property
    def environment(self):
        if self.env is None:
            return None
        return {**os.environ, **{name: str(value) for name, value in self.env.items()}}


HERE = Place()


def bash():
    found = shutil.which("bash")
    if found is None:
        message = "bash is not available on this machine"
        raise FileNotFoundError(message)
    return found


def as_input(given: object):
    if isinstance(given, str):
        return given.encode()
    if given is None or isinstance(given, bytes):
        return given
    message = f"input takes text or bytes, not {type(given).__name__}"
    raise TypeError(message)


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
        self,
        cmd: str,
        stdout: BinaryIO | int,
        stderr: BinaryIO | int,
        place: Place,
        *,
        in_job: bool,
        stdin: int,
    ):
        """A fresh bash."""
        # The machine is the boundary.
        process = await asyncio.create_subprocess_exec(
            bash(),
            "-c",
            cmd,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            cwd=place.cwd,
            env=place.environment,
            start_new_session=True,
        )
        if in_job:
            self.job_groups.add(process.pid)
        return process

    async def run(
        self,
        cmd: str,
        timeout: float | None,
        in_job: bool,
        place: Place = HERE,
        given: bytes | None = None,
    ) -> Result:
        """A command still running after `timeout` seconds is stopped with every process in its group. It
        reads `given` from its stdin. Without, stdin is closed, so an interactive prompt gets end of input
        and exits."""
        pipe = asyncio.subprocess.PIPE
        stdin = asyncio.subprocess.DEVNULL if given is None else pipe
        process = await self.start(cmd, pipe, pipe, place, in_job=in_job, stdin=stdin)
        feeding = asyncio.ensure_future(feed(process.stdin, given))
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
        finally:
            _ = feeding.cancel()
        if pending:
            # The readers keep draining and drop what they read, so a lingering writer never blocks.
            detached = True
            notes.append("a process it started still writes; its later output is dropped, so use bg() for it")
        if out.cut or err.cut:
            notes.append(f"kept the first {CAPTURE_BYTES} bytes of each stream")
        return Result(out.text(), err.text(), cast("int", process.returncode), "; ".join(notes))

    async def detached(self, cmd: str, place: Place, logs: tuple[BinaryIO, BinaryIO]) -> int:
        """A `bg` command, writing to the job's logs."""
        process = await self.start(cmd, *logs, place, in_job=True, stdin=asyncio.subprocess.DEVNULL)
        try:
            return await process.wait()
        except BaseException:
            kill_group(process.pid)
            raise
