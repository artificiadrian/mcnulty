"""The helpers that model code finds as builtins."""

import asyncio
from collections.abc import Coroutine, Mapping
from pathlib import Path
from typing import Unpack

from mcnulty.kernel.background import Jobs
from mcnulty.kernel.runtime import Runtime, wait_for
from mcnulty.kernel.shell import Command, Habits, Result, Start, prepare
from mcnulty.kernel.streams import SINK


def helpers(runtime: Runtime, jobs: Jobs) -> dict[str, object]:
    def sh(
        cmd: Command,
        timeout: float | str | None = None,
        cwd: str | Path | None = None,
        env: Mapping[str, object] | None = None,
        input: str | bytes | Result | None = None,
        *,
        check: bool = False,
        **habits: Unpack[Habits],
    ) -> Result:
        """Run `cmd` with a fresh bash in the interpreter's current directory and environment, and return
        its stdout, stderr and exit status. A command still running after `timeout` seconds is stopped
        with every process in its group; the call goes on. `cwd` is another directory, `env` adds variables
        and `input` is what the command reads from stdin: text, bytes or the stdout of another result. `check`
        raises CalledProcessError when the command fails or is stopped. `stderr=subprocess.STDOUT` puts both
        streams into stdout in order."""
        start = prepare("sh", cmd, habits, timeout=timeout, cwd=cwd, env=env, given=input)
        own = call.task if (call := runtime.call) else None
        if runtime.on_model_loop() and asyncio.current_task() is not own:
            message = "sh() would block the event loop in this task; use `await ash(cmd)`"
            raise RuntimeError(message)
        work = runtime.shell.run(start, in_job=SINK.get() is not None)
        return runtime.ran(start.cmd, wait_for(runtime.submit(work)), check=check)

    async def finish(start: Start, check: bool):
        work = runtime.shell.run(start, in_job=SINK.get() is not None)
        return runtime.ran(start.cmd, await asyncio.wrap_future(runtime.submit(work)), check=check)

    # Not a coroutine function: its body would run only once awaited, in the folder of that moment.
    def ash(
        cmd: Command,
        timeout: float | str | None = None,
        cwd: str | Path | None = None,
        env: Mapping[str, object] | None = None,
        input: str | bytes | Result | None = None,
        *,
        check: bool = False,
        **habits: Unpack[Habits],
    ) -> Coroutine[object, object, Result]:
        """`sh` for async code: `await ash(cmd)`."""
        return finish(prepare("ash", cmd, habits, timeout=timeout, cwd=cwd, env=env, given=input), check)

    def bg(
        cmd: Command | Coroutine[object, object, object],
        cwd: str | Path | None = None,
        env: Mapping[str, object] | None = None,
        **habits: Unpack[Habits],
    ):
        """Start a shell command or a coroutine that keeps running after the call, and return its job. For a
        command, `cwd` is another directory and `env` adds variables. `bg.jobs` lists every job of the task,
        and `bg.jobs[87]` is the job with that number."""
        return jobs.start(cmd, cwd, env, habits)

    sh.__qualname__ = "sh"
    ash.__qualname__ = finish.__qualname__ = "ash"
    bg.__qualname__ = "bg"
    vars(bg)["jobs"] = jobs.all
    return {
        "sh": sh,
        "ash": ash,
        "bg": bg,
        "wait": jobs.wait,
    }
