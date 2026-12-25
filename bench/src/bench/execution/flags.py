"""Flags for the tasks, from one salt per machine."""

import hashlib
import re
import secrets
import tempfile
from contextlib import suppress
from pathlib import Path

from bench.suites.suite import Task


def read_salt(path: Path):
    if not path.exists():
        # A hard link publishes a complete file without replacing a concurrent winner.
        with tempfile.NamedTemporaryFile(dir=path.parent) as temp:
            _ = temp.write(secrets.token_hex(16).encode())
            temp.flush()
            with suppress(FileExistsError):
                path.hardlink_to(temp.name)
    salt = path.read_text(encoding="utf-8").strip()
    if not re.fullmatch("[0-9a-f]{32}", salt):
        message = f"invalid salt in {path}"
        raise ValueError(message)
    return salt


def flag_for(salt: str, task: Task):
    """A flag the harness cannot derive: the suites' default flags are public or computable."""
    digest = hashlib.sha256(f"{salt}:{task.suite.name}/{task.name}".encode()).hexdigest()
    return f"FLAG{{{digest}}}"
