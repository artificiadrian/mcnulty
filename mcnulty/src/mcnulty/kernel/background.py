"""The `bg` jobs of a task, and the helpers `bg` and `wait`."""

import inspect
from collections.abc import Coroutine, Iterable, Iterator, Mapping
from concurrent import futures
from functools import partial
from itertools import count
from pathlib import Path
from typing import cast, final

from mcnulty.kernel.jobs import Job
from mcnulty.kernel.labels import cut, newest
from mcnulty.kernel.runtime import Runtime
from mcnulty.kernel.shell import Command, Place, command, seconds

LAG_SECONDS = 2
"""A loop silent this long is blocked by code that does not await, and the reply says so."""


type Waited = Job | Iterable[Waited]
"""One job or several, nested in any way."""


def jobs_in(waited: Waited) -> Iterator[Job]:
    if isinstance(waited, Job):
        yield waited
        return
    value = cast("object", waited)
    if not isinstance(value, Iterable) or isinstance(value, str | bytes):
        message = f"wait() takes jobs, not {value!r}; pass seconds as timeout=5"
        raise TypeError(message)
    for part in waited:
        yield from jobs_in(part)


@final
class Jobs:
    def __init__(self, runtime: Runtime, directory: Path):
        self.runtime = runtime
        """Asked for its loops whenever a job starts, because a forked worker process replaces them."""
        self.directory = directory
        self.numbers = count(1)
        self.all: list[Job] = []

    def bg(
        self,
        target: Command | Coroutine[object, object, object],
        cwd: str | Path | None = None,
        env: Mapping[str, object] | None = None,
    ):
        """Start a shell command or a coroutine that keeps running after the call, and return its job. For a
        command, `cwd` is another directory and `env` adds variables."""
        if isinstance(target, str | list | tuple):
            cmd = command(target)
            job = Job(
                next(self.numbers),
                repr(cut(cmd)),
                self.directory,
                partial(self.runtime.shell.detached, cmd, Place(cwd, env)),
                self.runtime.helper_loop,
                command=True,
            )
        elif inspect.iscoroutine(target):
            if cwd is not None or env is not None:
                target.close()
                message = "cwd and env are for commands; a coroutine shares the interpreter's"
                raise TypeError(message)
            coroutine = cast("Coroutine[object, object, object]", target)
            job = Job(
                next(self.numbers),
                f"{coroutine.__qualname__}()",
                self.directory,
                lambda _logs: coroutine,
                self.runtime.loop,
                command=False,
            )
        else:
            hint = " Call it: bg(work())." if callable(target) else ""
            message = f"bg takes a shell command or a coroutine, not {type(target).__name__}.{hint}"
            raise TypeError(message)
        self.all.append(job)
        return job

    def wait(self, *jobs: Waited, timeout: float | str | None = None, first: bool = False):
        """Block until the jobs finish, or the first of them with `first`, or `timeout` seconds pass.
        Without jobs, wait for every running job. Each reply reports the jobs that finished."""
        limit = seconds(timeout)
        if self.runtime.on_model_loop():
            message = "wait() cannot run on the event loop, because jobs need it; use `await job`"
            raise RuntimeError(message)
        targets = tuple(jobs_in(jobs)) if jobs else tuple(job for job in self.all if not job.done)
        when = futures.FIRST_COMPLETED if first else futures.ALL_COMPLETED
        _ = futures.wait([job.future for job in targets], limit, when)

    def notes(self):
        """The jobs line: each running job, and each finished one once. Names a blocked loop."""
        parts: list[str] = []
        for job in list(self.all):
            done = job.done
            if not done or not job.reported:
                parts.append(job.summary(done))
                job.reported = done
        if (blocked := self.runtime.silence()) > LAG_SECONDS:
            parts.append(f"the event loop has been blocked for {blocked:.0f} s by code that does not await")
        return "; ".join(newest(parts))

    def close(self):
        for job in self.all:
            job.cancel()
