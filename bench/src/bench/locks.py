import fcntl
import tempfile
from contextlib import contextmanager
from pathlib import Path


class BusyError(Exception):
    """Another run holds the lock."""


def lock_path(name: str):
    return Path(tempfile.gettempdir()) / f"{name}.lock"


@contextmanager
def exclusive(name: str, *, wait: bool):
    """Hold a lock shared by every run on this machine, since Docker names and checkouts are too."""
    with lock_path(name).open("a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            message = f"another run of {name} is active"
            raise BusyError(message) from None
        yield


def is_locked(name: str):
    try:
        with exclusive(name, wait=False):
            return False
    except BusyError:
        return True


def batch_lock(run_dir: Path):
    """The lock `bench run` holds while it works on a batch."""
    return f"bench-batch-{run_dir.name}"
