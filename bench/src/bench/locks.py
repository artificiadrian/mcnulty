import fcntl
from contextlib import contextmanager
from pathlib import Path

from bench import paths


class BusyError(Exception):
    """Another run holds the lock."""


def lock_path(name: str):
    return paths.LOCKS / f"{name}.lock"


@contextmanager
def lock(name: str, kind: int):
    path = lock_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, kind)
        except BlockingIOError:
            message = f"another run of {name} is active"
            raise BusyError(message) from None
        yield


def exclusive(name: str, *, wait: bool):
    """Hold a lock that no other process on this machine can hold."""
    return lock(name, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)


def shared(name: str):
    """Hold a lock together with others, while nobody has it exclusively."""
    return lock(name, fcntl.LOCK_SH | fcntl.LOCK_NB)


def is_locked(name: str):
    try:
        with exclusive(name, wait=False):
            return False
    except BusyError:
        return True


def batch_lock(run_dir: Path):
    """The lock `bench run` holds while it works on a batch."""
    return f"bench-batch-{run_dir.name}"
