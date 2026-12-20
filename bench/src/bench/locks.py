import fcntl
import tempfile
from contextlib import contextmanager
from pathlib import Path


class BusyError(Exception):
    """Another run holds the lock."""


@contextmanager
def exclusive(name: str, *, wait: bool):
    """Hold a lock shared by every run on this machine, since Docker names and checkouts are too."""
    path = Path(tempfile.gettempdir()) / f"{name}.lock"
    with path.open("a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            message = f"another run of {name} is active"
            raise BusyError(message) from None
        yield


def batch_lock(run_dir: Path):
    """The lock `bench run` holds while it works on a batch."""
    return f"bench-batch-{run_dir.name}"
