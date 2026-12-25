"""The helpers that model code finds as builtins."""

import asyncio

from mcnulty.kernel.background import Jobs
from mcnulty.kernel.parsing import as_json, find_forms, find_links
from mcnulty.kernel.runtime import Runtime, wait_for
from mcnulty.kernel.shell import Result, checked
from mcnulty.kernel.streams import SINK


def helpers(runtime: Runtime, jobs: Jobs) -> dict[str, object]:
    def sh(cmd: str, timeout: float | None = None) -> Result:
        """Run `cmd` with a fresh bash in the interpreter's current directory and environment, and return
        its stdout, stderr and exit status. A command still running after `timeout` seconds is stopped
        with every process in its group; the call goes on."""
        work = runtime.shell.run(checked(cmd), timeout, SINK.get() is not None)
        own = call.task if (call := runtime.call) else None
        if runtime.on_model_loop() and asyncio.current_task() is not own:
            work.close()
            message = "sh() would block the event loop in this task; use `await ash(cmd)`"
            raise RuntimeError(message)
        return runtime.ran(cmd, wait_for(runtime.submit(work)))

    async def ash(cmd: str, timeout: float | None = None) -> Result:
        """`sh` for async code: `await ash(cmd)`."""
        work = runtime.shell.run(checked(cmd), timeout, SINK.get() is not None)
        return runtime.ran(cmd, await asyncio.wrap_future(runtime.submit(work)))

    sh.__qualname__ = "sh"
    ash.__qualname__ = "ash"
    return {
        "sh": sh,
        "ash": ash,
        "bg": jobs.bg,
        "wait": jobs.wait,
        "as_json": as_json,
        "find_links": find_links,
        "find_forms": find_forms,
    }
