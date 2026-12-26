"""The helpers that model code finds as builtins."""

import asyncio
from collections.abc import Mapping
from pathlib import Path

from mcnulty.kernel.background import Jobs
from mcnulty.kernel.runtime import Runtime, wait_for
from mcnulty.kernel.shell import Command, Place, Result, as_input, command, refuse_false, seconds
from mcnulty.kernel.streams import SINK


def helpers(runtime: Runtime, jobs: Jobs) -> dict[str, object]:
    def sh(
        cmd: Command,
        timeout: float | str | None = None,
        cwd: str | Path | None = None,
        env: Mapping[str, object] | None = None,
        input: str | bytes | None = None,
        *,
        check: bool = False,
        shell: bool = True,
        capture_output: bool = True,
        text: bool = True,
        universal_newlines: bool = True,
    ) -> Result:
        """Run `cmd` with a fresh bash in the interpreter's current directory and environment, and return
        its stdout, stderr and exit status. A command still running after `timeout` seconds is stopped
        with every process in its group; the call goes on. `cwd` is another directory, `env` adds variables
        and `input` is what the command reads from stdin. `check` raises CalledProcessError when the command
        fails or is stopped."""
        refuse_false(
            shell=shell, capture_output=capture_output, text=text, universal_newlines=universal_newlines
        )
        cmd, limit, given = command(cmd), seconds(timeout), as_input(input)
        work = runtime.shell.run(cmd, limit, SINK.get() is not None, Place(cwd, env), given)
        own = call.task if (call := runtime.call) else None
        if runtime.on_model_loop() and asyncio.current_task() is not own:
            work.close()
            message = "sh() would block the event loop in this task; use `await ash(cmd)`"
            raise RuntimeError(message)
        return runtime.ran(cmd, wait_for(runtime.submit(work)), check=check)

    async def ash(
        cmd: Command,
        timeout: float | str | None = None,
        cwd: str | Path | None = None,
        env: Mapping[str, object] | None = None,
        input: str | bytes | None = None,
        *,
        check: bool = False,
        shell: bool = True,
        capture_output: bool = True,
        text: bool = True,
        universal_newlines: bool = True,
    ) -> Result:
        """`sh` for async code: `await ash(cmd)`."""
        refuse_false(
            shell=shell, capture_output=capture_output, text=text, universal_newlines=universal_newlines
        )
        cmd, limit, given = command(cmd), seconds(timeout), as_input(input)
        work = runtime.shell.run(cmd, limit, SINK.get() is not None, Place(cwd, env), given)
        return runtime.ran(cmd, await asyncio.wrap_future(runtime.submit(work)), check=check)

    sh.__qualname__ = "sh"
    ash.__qualname__ = "ash"
    return {
        "sh": sh,
        "ash": ash,
        "bg": jobs.bg,
        "wait": jobs.wait,
    }
