"""Locks between Bench processes. They end with their process, so they also show what is live."""

import fcntl
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep

from bench import paths

READER_SECONDS = 1
"""Longer than `is_locked` ever holds a lock."""


class BusyError(Exception):
    """Another run holds the lock."""


def lock_path(name: str):
    return paths.LOCKS / f"{name}.lock"


@contextmanager
def lock(name: str, kind: int, patience: float = 0):
    path = lock_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        deadline = monotonic() + patience
        while True:
            try:
                fcntl.flock(handle, kind)
                break
            except BlockingIOError:
                if monotonic() >= deadline:
                    message = f"another run of {name} is active. Wait until it ends"
                    raise BusyError(message) from None
            sleep(0.02)
        yield


def exclusive(name: str, *, wait: bool):
    """Hold a lock that no other process on this machine can hold."""
    return lock(name, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)


def claim(name: str):
    """`exclusive` for a lock that others look at with `is_locked`, which can hold it for a moment."""
    return lock(name, fcntl.LOCK_EX | fcntl.LOCK_NB, READER_SECONDS)


def shared(name: str):
    """Hold a lock together with others, while nobody has it exclusively."""
    return lock(name, fcntl.LOCK_SH | fcntl.LOCK_NB)


def is_locked(name: str):
    """Whether somebody holds the lock exclusively. Any number of callers can ask at once."""
    try:
        with shared(name):
            return False
    except BusyError:
        return True


def batch_lock(run_dir: Path):
    """The lock `bench run` holds while it works on a batch."""
    return f"bench-batch-{run_dir.name}"
