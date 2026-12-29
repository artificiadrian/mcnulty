"""Writes lines for a person at a terminal, or plain ones for a file or another program.

Task names, batch names and errors can hold terminal control codes, so all text passes `clean` first."""

import errno
import logging
import os
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from enum import StrEnum
from typing import TextIO, final, override

COLUMNS = 80
"""For a terminal that does not say how wide it is."""


class Style(StrEnum):
    """A color says how something went, or in cyan what to type or open. The words say it too."""

    BOLD = "1"
    DIM = "2"
    RED = "31"
    GREEN = "32"
    YELLOW = "33"
    CYAN = "36"


@dataclass(frozen=True, slots=True)
class Mark:
    """A status. Its sign and color appear only in a terminal, its word everywhere."""

    sign: str
    word: str
    color: Style


WORD_CELLS = 9
"""The longest status word, `cancelled`."""

WARNING = Mark("!", "warning", Style.YELLOW)
PROBLEM = Mark("✗", "error", Style.RED)


def clean(text: str):
    """One line that no terminal can take for a command. What cannot be printed appears as an escape."""
    return "".join(char if char.isprintable() else char.encode("unicode_escape").decode() for char in text)


def cells(text: str):
    """How many columns a terminal needs for the text."""
    return sum(
        0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in "WF" else 1
        for char in text
    )


def clip(text: str, columns: int):
    """The text, or as much of it as fits, with an ellipsis."""
    if cells(text) <= columns:
        return text
    while text and cells(text) >= columns:
        text = text[:-1]
    return f"{text}…" if columns > 0 else ""


RUNNER = "uv run"
"""How a user starts Bench, for the commands that it prints."""


def wrap(text: str, columns: int, indent: str = ""):
    """Break a text between words. Later lines start with `indent`. A longer word, such as a path, stays
    whole, and so does a Bench command at the end, so that they can be copied."""
    lead = text[: len(text) - len(text.lstrip())]
    prose, runner, command = text.partition(f"{RUNNER} ")
    first, *rest = [*prose.split(), *([runner + command] if runner else [])] or [""]
    lines = [lead + first]
    for word in rest:
        if cells(lines[-1]) + 1 + cells(word) <= columns:
            lines[-1] += f" {word}"
        else:
            lines.append(indent + word)
    return lines


def silence(stream: TextIO):
    """Send what follows nowhere, once the reader is gone. Python also writes when it exits."""
    with suppress(OSError, ValueError):
        nowhere = os.open(os.devnull, os.O_WRONLY)
        try:
            _ = os.dup2(nowhere, stream.fileno())
        finally:
            os.close(nowhere)


type Parts = Mapping[str, Style]
"""Texts within a line, and how to show them."""

NO_PARTS: Parts = frozendict()


@dataclass(frozen=True, slots=True)
class Output:
    """Standard output or standard error, and what may be written there."""

    stream: TextIO
    terminal: bool
    live: bool
    """Whether lines can be updated in place."""
    color: bool
    home: str
    """The user's home folder, shown as `~`."""

    @property
    def columns(self):
        """The terminal's present width. None for anything else, where lines keep their length."""
        if not self.terminal:
            return None
        try:
            return os.get_terminal_size(self.stream.fileno()).columns or COLUMNS
        except OSError, ValueError:
            return COLUMNS

    def text(self, text: str):
        """Safe to print, with `~` for the home folder. A quoted path keeps the folder, because no shell
        expands a quoted `~`."""
        return re.sub(rf"(?<![^\s(]){re.escape(self.home)}(?=/)", "~", clean(text))

    def paint(self, text: str, style: Style | None):
        return f"\x1b[{style}m{text}\x1b[0m" if self.color and style and text else text

    def decorate(self, line: str, style: Style | None = None, parts: Parts = NO_PARTS):
        """Color a fitted line: `parts` in their own style, a Bench command in cyan, the rest in `style`."""
        if not self.color:
            return line
        styles = {self.text(part): own for part, own in parts.items() if part}
        known = "|".join(re.escape(part) for part in sorted(styles, key=len, reverse=True))
        command = rf"{re.escape(RUNNER)} bench\b.*"
        pieces = re.split(f"({known}|{command})" if known else f"({command})", line)
        # Every second piece is a match.
        return "".join(
            self.paint(piece, styles.get(piece, Style.CYAN) if n % 2 else style)
            for n, piece in enumerate(pieces)
        )

    def write(self, text: str):
        """A reader that has seen enough, such as `head`, or a terminal that was closed is no error."""
        try:
            _ = self.stream.write(text)
            self.stream.flush()
        except OSError as error:
            if error.errno not in (errno.EPIPE, errno.EIO):
                raise
            silence(self.stream)

    def fit(self, text: str, indent: str = ""):
        """The text as lines that fit the terminal."""
        columns = self.columns
        shown = self.text(text)
        return [shown] if columns is None or cells(shown) <= columns else wrap(shown, columns, indent)

    def line(self, text: str = "", indent: str = "", *, style: Style | None = None, parts: Parts = NO_PARTS):
        self.write("".join(f"{self.decorate(line, style, parts)}\n" for line in self.fit(text, indent)))

    def lines(self, texts: Iterable[str], *, heading: Style | None = None, parts: Parts = NO_PARTS):
        """Each keeps its own indentation when it needs more lines. `heading` is for those without one."""
        for text in texts:
            size = len(text) - len(text.lstrip())
            self.line(text, " " * (size + 2), style=None if size else heading, parts=parts)

    def problem(self, text: str):
        """Why a command stops, each line with its fix."""
        for line in text.splitlines():
            self.line(line, "  ", style=Style.RED)

    def remark(self, text: str, mark: Mark | None):
        """A message of Bench's own, with its traceback if it has one."""
        lines = text.splitlines()
        if mark and lines:
            self.notice(mark, lines.pop(0))
        for line in lines:
            self.line(line, "  ")

    def command(self, text: str):
        """A command on its own line, in one piece."""
        self.write(f"  {self.paint(self.text(text), Style.CYAN)}\n")

    def row(self, mark: Mark, *facts: str, note: str = ""):
        """One status line. The note goes below when it does not fit. The first fact is what it is about."""
        self.write("".join(f"{line}\n" for line in self.fit_row(mark, facts, note)))

    def notice(self, mark: Mark, text: str):
        """A status and a text, whose later lines start below the first."""
        columns = self.columns
        shown = self.text(text)
        if columns is None:
            self.write(f"{mark.word:{WORD_CELLS}} {shown}\n")
            return
        label = f"  {mark.sign} {mark.word:{WORD_CELLS}} "
        first, *rest = [self.decorate(line) for line in wrap(shown, columns - len(label))]
        lines = [self.paint(label.rstrip(), mark.color) + label[len(label.rstrip()) :] + first]
        lines += [" " * len(label) + line for line in rest]
        self.write("".join(f"{line}\n" for line in lines))

    def fit_row(self, mark: Mark, facts: Iterable[str], note: str):
        columns = self.columns
        label = f"{mark.sign} {mark.word}" if self.terminal else mark.word
        size = WORD_CELLS + len(label) - len(mark.word)
        indent = "  " if self.terminal else ""
        name, *more = map(self.text, facts)
        head = "  ".join((f"{indent}{label:{size}} {name}", *more))
        note = self.text(note)
        whole = f"{head}  {note}".rstrip() if note else head.rstrip()
        if columns is None or cells(whole) <= columns:
            lines = [whole]
        elif cells(head.rstrip()) <= columns:
            lines = [head.rstrip(), *wrap(f"    {note}", columns, "    ")]
        else:
            lines = wrap(whole, columns, "    ")
        if more and lines[0].startswith(head.rstrip()):
            start = len(head) - len("  ".join(more))
            end = len(head.rstrip())
            lines[0] = lines[0][:start] + self.paint(lines[0][start:end], Style.DIM) + lines[0][end:]
        return [lines[0].replace(label, self.paint(label, mark.color), 1), *lines[1:]]


@dataclass(frozen=True, slots=True)
class Console:
    out: Output
    """Results."""
    err: Output
    """Progress, warnings and errors."""


def read_output(stream: TextIO, environ: Mapping[str, str]):
    try:
        terminal = stream.isatty()
    except ValueError:
        # Closed.
        terminal = False
    live = terminal and environ.get("TERM") != "dumb"
    return Output(
        stream=stream,
        terminal=terminal,
        live=live,
        color=live and not environ.get("NO_COLOR"),
        home=os.path.expanduser("~"),
    )


def read_console(out: TextIO, err: TextIO, environ: Mapping[str, str]):
    return Console(read_output(out, environ), read_output(err, environ))


@final
class Relay(logging.Handler):
    """Hands each log message on with its status."""

    def __init__(self, show: Callable[[str, Mark | None], None]):
        super().__init__()
        self.show = show

    @override
    def emit(self, record: logging.LogRecord):
        level = record.levelno
        mark = PROBLEM if level >= logging.ERROR else WARNING if level >= logging.WARNING else None
        self.show(self.format(record), mark)


@contextmanager
def relayed_logs(stream: TextIO, show: Callable[[str, Mark | None], None]):
    """Hand Bench's log messages to `show` instead of writing them to `stream`."""
    root = logging.getLogger()
    direct = [
        handler
        for handler in root.handlers
        if isinstance(handler, Relay) or getattr(handler, "stream", None) is stream
    ]
    relay = Relay(show)
    for handler in direct:
        root.removeHandler(handler)
    root.addHandler(relay)
    try:
        yield
    finally:
        root.removeHandler(relay)
        for handler in direct:
            root.addHandler(handler)
