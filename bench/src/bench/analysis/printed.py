"""What a call's code printed, without what McNulty adds to it."""

import re

from bench.capture.events import RUN
from bench.records import Record

# McNulty puts a header above what a `run` call printed, and up to a few footer lines below it.
HEADER = re.compile(r"\[call (\d{1,9})(?:, exit (\d{1,3}))?\](?:\n|\Z)", re.ASCII)
FOOTERS = (
    "jobs",
    "saved before the stop",
    "defined",
    "imported",
    "already a builtin helper, and del brings it back",
    "still defined from an earlier call with the same code",
)
FOOTER = re.compile(rf"\[(?:{'|'.join(FOOTERS)}): .*\]")
# Where McNulty cuts a long output, it names the call's own file, so two equal outputs differ there.
CUT = re.compile(r"^(\[… \d+ bytes cut; .*)/calls/\d+\.out …\]$", re.ASCII | re.MULTILINE)


class Printed(Record):
    """An output without McNulty's header."""

    text: str
    call: int | None = None
    """McNulty's number of the call, from the header."""
    exit: int | None = None
    """The exit status in the header, which names only a failure's."""


def read_output(tool: str | None, text: str):
    """`tool` is the name of the call, None for an output that no call matches."""
    header = HEADER.match(text) if tool == RUN else None
    if header is None:
        return Printed(text=text)
    number, status = header.groups()
    return Printed(text=text[header.end() :], call=int(number), exit=int(status) if status else None)


def without_footer(text: str):
    while True:
        rest, newline, line = text.rpartition("\n")
        if not newline or not FOOTER.fullmatch(line):
            return text
        text = rest


def own_output(tool: str | None, output: Printed):
    """What the code itself printed, equal for calls that printed the same."""
    text = CUT.sub(r"\1 …]", without_footer(output.text)) if tool == RUN else output.text
    return text.strip()
