"""What the interpreter and the controller ask of the Linux kernel. Elsewhere it does nothing."""

import ctypes
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import cast

# Linux prctl operations.
PR_SET_DUMPABLE = 4
PR_SET_NAME = 15
PR_SET_CHILD_SUBREAPER = 36
MEMORY_EVENTS = Path("/sys/fs/cgroup/memory.events")
"""The container's own counts, with cgroup v2."""


def prepare_linux():
    """On Linux: adopt orphans, so a double fork stays under this process and a timeout can still stop it;
    take a name that `pkill python3` misses; and be the OOM killer's first choice, with every model process,
    so memory pressure never takes the controller. Returns whether orphans are adopted."""
    if sys.platform != "linux":
        return False
    with suppress(OSError):
        _ = Path("/proc/self/oom_score_adj").write_text("1000", encoding="ascii")
    _ = prctl(PR_SET_NAME, b"mcnulty-kernel")
    # A host that refuses still runs. Ordinary children remain visible without it.
    return adopt_orphans()


def adopt_orphans():
    """On Linux: become the parent of every process below whose own parent ends, unless a process in between
    adopts it. Returns whether this works."""
    return sys.platform == "linux" and prctl(PR_SET_CHILD_SUBREAPER, 1)


def memory_kills():
    """How many processes of this container Linux has killed because memory ran out. 0 where that is not
    known."""
    try:
        lines = MEMORY_EVENTS.read_text(encoding="ascii").splitlines()
    except OSError:
        return 0
    return next((int(line.split()[1]) for line in lines if line.startswith("oom_kill ")), 0)


def prctl(option: int, argument: int | bytes):
    """Linux's prctl with one argument. Returns whether it succeeded."""
    call = cast("Callable[..., int]", ctypes.CDLL(None, use_errno=True).prctl)
    value = ctypes.c_char_p(argument) if isinstance(argument, bytes) else ctypes.c_ulong(argument)
    zero = ctypes.c_ulong(0)
    return call(ctypes.c_int(option), value, zero, zero, zero) == 0
