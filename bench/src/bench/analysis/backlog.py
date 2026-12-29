"""Work that a page asks for and does not wait for."""

import logging
from collections.abc import Callable
from pathlib import Path
from threading import Event, Lock, Thread
from typing import final

logger = logging.getLogger(__name__)

type Work = Callable[[], None]


@final
class Backlog:
    """Runs jobs one at a time in a thread of its own. The job asked for last goes first, because its page is
    the one that somebody looks at."""

    def __init__(self):
        self.lock = Lock()
        self.jobs: dict[Path, tuple[Work, Event]] = {}
        """The waiting jobs by the run they read, the next one at the end."""
        self.current: tuple[Path, Event] | None = None

    def ask(self, run_dir: Path, work: Work):
        """Returns what is set once the job ended. A run that already waits moves to the front."""
        with self.lock:
            if self.current and self.current[0] == run_dir:
                return self.current[1]
            _, done = self.jobs.pop(run_dir, (work, Event()))
            self.jobs[run_dir] = (work, done)
            if self.current is None:
                self.current = (run_dir, done)
                Thread(target=self._work, name="backlog", daemon=True).start()
            return done

    def _next(self):
        with self.lock:
            if not self.jobs:
                # The thread ends here, so the next job needs a new one.
                self.current = None
                return None
            run_dir, (work, done) = self.jobs.popitem()
            self.current = (run_dir, done)
            return work, done

    def _work(self):
        while job := self._next():
            work, done = job
            try:
                work()
            except Exception:
                logger.exception("A timeline could not be read in the background")
            finally:
                done.set()
