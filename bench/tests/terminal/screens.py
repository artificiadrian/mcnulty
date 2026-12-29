"""Terminals for tests: one of any width, and what it shows after the output of a command."""

import fcntl
import os
import re
import struct
import termios
import tty
from collections.abc import Mapping
from contextlib import contextmanager
from threading import Thread
from time import monotonic, sleep
from typing import final

from bench.terminal.output import read_console

CONTROL = re.compile(r"\x1b\[(\d*)([A-Za-z])|\r|\n|[^\x1b\r\n]")


def screen(output: str):
    """The lines a terminal shows in the end. Knows only the codes that Bench uses, and fails on others."""
    lines, row, column = [""], 0, 0
    for match in CONTROL.finditer(output):
        text, code = match[0], match[2]
        if code == "J":
            lines[row:] = [lines[row][:column]]
        elif code == "A":
            row -= int(match[1])
            assert row >= 0
        elif code == "m":
            pass
        elif text == "\r":
            column = 0
        elif text == "\n":
            row += 1
            lines += [""] * (row + 1 - len(lines))
        else:
            assert text.isprintable(), text
            lines[row] = f"{lines[row][:column]:{column}}{text}{lines[row][column + 1 :]}"
            column += 1
    return [line.rstrip() for line in lines]


@final
class Terminal:
    def __init__(self, leader: int, follower: int):
        self.leader = leader
        self.follower = follower
        self.data = b""

    def read(self):
        while True:
            try:
                chunk = os.read(self.leader, 65536)
            except OSError:
                return
            if not chunk:
                return
            self.data += chunk

    @property
    def text(self):
        # A character can still be incomplete.
        return self.data.decode(errors="ignore")

    def wait_for(self, text: str):
        end = monotonic() + 20
        while text not in self.text:
            assert monotonic() < end, self.text
            sleep(0.01)


@contextmanager
def terminal(columns: int, environ: Mapping[str, str]):
    """A console whose two streams are one terminal. The output is complete once the block ends."""
    leader, follower = os.openpty()
    _ = tty.setraw(follower)
    _ = fcntl.ioctl(follower, termios.TIOCSWINSZ, struct.pack("HHHH", 24, columns, 0, 0))
    seen = Terminal(leader, follower)
    reader = Thread(target=seen.read)
    reader.start()
    try:
        with (
            os.fdopen(os.dup(follower), "w", encoding="utf-8") as out,
            os.fdopen(os.dup(follower), "w", encoding="utf-8") as err,
        ):
            yield seen, read_console(out, err, environ)
    finally:
        os.close(follower)
        reader.join()
        os.close(leader)
