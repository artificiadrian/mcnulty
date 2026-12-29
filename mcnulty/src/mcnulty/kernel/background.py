"""The `bg` jobs of a task, and what `bg` and `wait` do."""

import inspect
from collections.abc import Coroutine, Iterable, Iterator, Mapping
from concurrent import futures
from functools import partial
from itertools import count
from pathlib import Path
from typing import cast, final, override

from mcnulty.kernel.jobs import CommandJob, CoroutineJob, Job
from mcnulty.kernel.labels import STATE_CHARACTERS, cut, fitting, newest
from mcnulty.kernel.runtime import Runtime
from mcnulty.kernel.shell import Command, Habits, Result, prepare, seconds

LAG_SECONDS = 2
"""A loop silent this long is blocked by code that does not await, and the reply says so."""
LIST_BYTES = 4096
"""For the printed list of jobs, half of a reply."""


type Waited = Job | Iterable[Waited]
"""One job or several, nested in any way."""


def jobs_in(waited: Waited) -> Iterator[Job]:
    if isinstance(waited, Job):
        yield waited
        return
    value = cast("object", waited)
    if not isinstance(value, Iterable) or isinstance(value, str | bytes | Result):
        message = f"wait() takes jobs, not {value!r}; pass seconds as timeout=5"
        if isinstance(value, int):
            message += f" and a job by its number as bg.jobs[{value}]"
        raise TypeError(message)
    for part in waited:
        yield from jobs_in(part)


@final
class JobList:
    """The jobs of the task, by number."""

    def __init__(self):
        self.jobs: list[Job] = []

    def __iter__(self):
        return iter(tuple(self.jobs))

    def __len__(self):
        return len(self.jobs)

    def __getitem__(self, number: int):
        for job in self:
            if job.number == number:
                return job
        known = ", ".join(newest([str(job.number) for job in self]))
        message = f"no job has the number {number!r}; " + (
            f"the jobs are {known}" if known else "none started"
        )
        raise IndexError(message)

    @override
    def __repr__(self):
        """One line per job, by number. Those that ended well give way first, then the oldest."""
        jobs = sorted(self, key=lambda job: (job.done and not job.failed, -job.number))
        lines = fitting((job.summary(job.done) for job in jobs), LIST_BYTES)
        shown = sorted(zip((job.number for job in jobs), lines, strict=False))
        hidden = len(jobs) - len(lines)
        more = [f"and {hidden} more; bg.jobs[n] is the job with number n"] if hidden else []
        return "\n".join([line for _, line in shown] + more) or "no jobs"


@final
class Jobs:
    def __init__(self, runtime: Runtime, directory: Path, last: int):
        """`last` is the highest job number of an earlier interpreter, so no job takes its name or files."""
        self.runtime = runtime
        """Asked for its loops whenever a job starts, because a forked worker process replaces them."""
        self.directory = directory
        self.earlier = last
        self.numbers = count(last + 1)
        self.all = JobList()

    @property
    def last(self):
        return max((job.number for job in self.all), default=self.earlier)

    def start(
        self,
        cmd: Command | Coroutine[object, object, object],
        cwd: str | Path | None,
        env: Mapping[str, object] | None,
        habits: Habits,
    ):
        if inspect.iscoroutine(cmd):
            if cwd is not None or env is not None or habits:
                cmd.close()
                message = "cwd and env are for commands; a coroutine shares the interpreter's"
                raise TypeError(message)
            coroutine = cast("Coroutine[object, object, object]", cmd)
            label = f"{coroutine.__qualname__}()"
            job = CoroutineJob(
                next(self.numbers), label, self.directory, lambda _logs: coroutine, self.runtime.loop
            )
        elif isinstance(cmd, str | list | tuple):
            start = prepare("bg", cmd, habits, cwd=cwd, env=env)
            work = partial(self.runtime.shell.detached, start)
            label = repr(cut(start.cmd))
            job = CommandJob(next(self.numbers), label, self.directory, work, self.runtime.helper_loop)
        else:
            hint = " Call it: bg(work())." if callable(cmd) else ""
            message = f"bg takes a shell command or a coroutine, not {type(cmd).__name__}.{hint}"
            raise TypeError(message)
        self.all.jobs.append(job)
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
        """The jobs line: each running job, and each finished one once. Failed jobs come first, then others
        that finished. What does not fit is counted, and a finished job among it waits for the next reply.
        Names a blocked loop."""
        news = [(job, job.done) for job in self.all]
        news = [(job, done) for job, done in news if not done or not job.reported or job.behind]
        news.sort(key=lambda entry: (not entry[0].failed, not entry[1]))
        parts = fitting((job.summary(done) for job, done in news), STATE_CHARACTERS)
        hidden = len(news) - len(parts)
        for job, done in news[: len(parts)]:
            job.reported = done
            job.behind = False
        if hidden:
            parts.append(f"and {hidden} more in bg.jobs")
        if (blocked := self.runtime.silence()) > LAG_SECONDS:
            parts.append(f"the event loop has been blocked for {blocked:.0f} s by code that does not await")
        return "; ".join(parts)

    def close(self):
        for job in self.all:
            job.cancel()
