"""Lines for the person who watches a run. They go to stderr, because stdout holds only the report."""

import os
import re
import sys
import textwrap
from collections.abc import Mapping
from enum import StrEnum
from typing import TextIO


class Style(StrEnum):
    BOLD = "1"
    DIM = "2"
    RED = "31"
    GREEN = "32"
    YELLOW = "33"
    CYAN = "36"


NO_PARTS: Mapping[str, Style] = frozendict()


def clean(text: str):
    """One line that no terminal can take for a command. What cannot be printed appears as an escape."""
    return "".join(char if char.isprintable() else char.encode("unicode_escape").decode() for char in text)


def width():
    """The columns of the terminal that stderr goes to, or None when it goes elsewhere."""
    try:
        # A terminal without a size reports zero.
        return os.get_terminal_size(sys.stderr.fileno()).columns or 80
    except OSError:
        return None


def fit(text: str, columns: int | None):
    """The text, broken between words where a terminal needs it. A path stays whole, so it can be copied."""
    text = clean(text)
    if columns is None:
        return text
    lines = textwrap.wrap(
        text, columns, subsequent_indent="  ", break_long_words=False, break_on_hyphens=False
    )
    return "\n".join(lines)


def colored(stream: TextIO):
    """Whether the stream is a terminal whose user has not turned colors off."""
    return stream.isatty() and os.environ.get("TERM") != "dumb" and not os.environ.get("NO_COLOR")


def paint(text: str, style: Style | None, stream: TextIO):
    return f"\x1b[{style}m{text}\x1b[0m" if style and text and colored(stream) else text


def say(text: str = "", style: Style | None = None, parts: Mapping[str, Style] = NO_PARTS):
    """Write a line, with `parts` of it in their own style. A closed terminal or a full disk must not end the
    run."""
    styles = {clean(part): own for part, own in parts.items() if part}
    known = "|".join(re.escape(part) for part in sorted(styles, key=len, reverse=True))
    try:
        for line in fit(text, width()).split("\n"):
            pieces = re.split(f"({known})", line) if known else [line]
            shown = "".join(paint(piece, styles.get(piece, style), sys.stderr) for piece in pieces)
            print(shown, file=sys.stderr, flush=True)
    except OSError:
        # Python writes what is left again when it exits, and would fail once more.
        _ = os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stderr.fileno())


def clock(seconds: float):
    minutes, rest = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{rest:02}" if hours else f"{minutes}:{rest:02}"


def dollars(usd: float):
    """With enough digits for one turn of a cheap model."""
    return "<$0.0001" if 0 < usd < 0.0001 else f"${usd:.4f}"
