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
    return prctl(PR_SET_CHILD_SUBREAPER, 1)


def prctl(option: int, argument: int | bytes):
    """Linux's prctl with one argument. Returns whether it succeeded."""
    call = cast("Callable[..., int]", ctypes.CDLL(None, use_errno=True).prctl)
    value = ctypes.c_char_p(argument) if isinstance(argument, bytes) else ctypes.c_ulong(argument)
    zero = ctypes.c_ulong(0)
    return call(ctypes.c_int(option), value, zero, zero, zero) == 0
