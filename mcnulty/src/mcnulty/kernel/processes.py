"""Finds, stops and reaps the processes under the interpreter."""

import os
import shutil
import signal
import subprocess
from collections.abc import Callable, Collection, Set
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from time import sleep


@dataclass(frozen=True, slots=True)
class Process:
    parent: int
    group: int
    zombie: bool


def processes():
    """Every process with its parent, group and whether it is a zombie. Linux reads /proc; other hosts ask
    ps, which macOS has."""
    found: dict[int, Process] = {}
    if Path("/proc").is_dir():
        for entry in Path("/proc").iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                text = (entry / "stat").read_text(encoding="utf-8")
            except OSError:
                continue
            tail = text.rsplit(")", 1)
            fields = tail[1].split() if len(tail) == 2 else []
            if len(fields) > 2:
                found[int(entry.name)] = Process(int(fields[1]), int(fields[2]), fields[0] == "Z")
        return found
    ps = shutil.which("ps")
    if ps is None:
        message = "ps is required to find child processes"
        raise RuntimeError(message)
    # which() returns an absolute path. ps is the host's process list, not model input.
    listing = subprocess.run(  # noqa: S603
        [ps, "-ax", "-o", "pid=,ppid=,pgid=,stat="], capture_output=True, text=True, check=True
    )
    for line in listing.stdout.splitlines():
        pid, parent, group, state = line.split(maxsplit=3)
        found[int(pid)] = Process(int(parent), int(group), state.startswith("Z"))
    return found


def below(table: dict[int, Process], root: int, keep: Collection[int] = ()):
    """The live processes under `root`. A process in `keep` is left out with everything under it."""
    children: dict[int, list[int]] = {}
    for pid, process in table.items():
        if not process.zombie:
            children.setdefault(process.parent, []).append(pid)
    found: list[int] = []
    queue = [root]
    while queue:
        for child in children.get(queue.pop(), ()):
            if child not in keep:
                found.append(child)
                queue.append(child)
    return found


def descendants(root: int):
    return below(processes(), root)


def kill_all(find: Callable[[], list[int]], rounds: int = 5):
    """SIGKILL what `find` returns until it returns nothing, so processes forked meanwhile go too. Returns
    whether it came to that."""
    for _ in range(rounds):
        found = find()
        if not found:
            return True
        for pid in found:
            with suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        sleep(0.05)
    return False


def kill_group(pid: int):
    """SIGKILL a whole group, which a trap cannot block."""
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


def reap(table: dict[int, Process]):
    """Collect exited orphans this process adopted, because unreaped they hold slots of the container's pid
    limit. A group leader may be a child whose Popen waits for its exit status, and the interpreter's own
    group holds the model's Popen children, so both are left. That also leaves an orphan that led its own
    group, such as a program started with `setsid`."""
    me, own = os.getpid(), os.getpgid(0)
    for pid, process in table.items():
        if process.zombie and process.parent == me and process.group not in (pid, own):
            with suppress(ChildProcessError):
                _ = os.waitpid(pid, os.WNOHANG)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """What already ran when a call started, so its timeout stops only what the call started."""

    existing: frozenset[int]
    groups: frozenset[int]
    """Groups of processes that existed, except the interpreter's own, which the model's Popen children
    share. An orphan keeps its group, so an earlier process's double fork stays spared."""


def snapshot():
    table = processes()
    reap(table)
    existing = below(table, os.getpid())
    own = os.getpgid(0)
    return Snapshot(frozenset(existing), frozenset(table[pid].group for pid in existing) - {own})


def stop_new_children(before: Snapshot, job_groups: Set[int]):
    """Stop processes this call started. Spare what existed before it, everything under that, and `bg`
    commands with everything they start. Jobs may add groups meanwhile, so each round reads `job_groups`
    again."""

    def started():
        table = processes()
        spared = before.groups | job_groups
        keep = before.existing | {pid for pid, process in table.items() if process.group in spared}
        return below(table, os.getpid(), keep)

    _ = kill_all(started)
