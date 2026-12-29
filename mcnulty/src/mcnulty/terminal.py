"""Lines for the person who watches a run. They go to stderr, because stdout holds only the report."""

import os
import sys
import textwrap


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


def say(text: str = ""):
    """Write a line. A closed terminal or a full disk must not end the run."""
    try:
        print(fit(text, width()), file=sys.stderr, flush=True)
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
