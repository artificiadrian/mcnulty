"""The tracebacks the model sees."""

import asyncio
import inspect
import traceback
from collections.abc import Iterator
from concurrent.futures import Future
from pathlib import Path
from typing import override

FORMAT_ERROR = traceback.TracebackException.from_exception
MACHINERY = (
    str(Path(__file__).parent),
    str(Path(asyncio.__file__).parent),
    str(Path(inspect.getfile(Future)).parent),
)
"""The kernel and the event loop plumbing between the model's code and the libraries it calls."""


class Trimmed(traceback.StackSummary):
    """A stack with runs of library frames left out, each replaced by one line."""

    def __init__(self, frames: list[traceback.FrameSummary], gaps: dict[int, int]):
        super().__init__(frames)
        self.gaps: dict[int, int] = gaps

    @override
    def format(self, **kwargs: bool) -> list[str]:
        lines: list[str] = []
        for index, frame in enumerate(self):
            if index in self.gaps:
                lines.append(f"  … {self.gaps[index]} library frames …\n")
            lines.append(self.format_frame_summary(frame, **kwargs))
        return lines


def trim(stack: traceback.StackSummary, *, outermost: bool):
    """Keep the model's frames and, of each run of library frames, the first and the last. The outermost
    exception starts at the model's code; one without model frames, such as a syntax error, keeps none."""
    frames = [frame for frame in stack if not frame.filename.startswith(MACHINERY)]
    if outermost:
        first = next((index for index, frame in enumerate(frames) if frame.filename == "<call>"), None)
        frames = [] if first is None else frames[first:]
    kept: list[traceback.FrameSummary] = []
    gaps: dict[int, int] = {}
    run: list[traceback.FrameSummary] = []
    for frame in [*frames, None]:
        if frame is not None and frame.filename != "<call>":
            run.append(frame)
            continue
        if len(run) > 2:
            kept.append(run[0])
            gaps[len(kept)] = len(run) - 2
            kept.append(run[-1])
        else:
            kept.extend(run)
        run = []
        if frame is not None:
            kept.append(frame)
    return Trimmed(kept, gaps)


def chain(error: traceback.TracebackException) -> Iterator[traceback.TracebackException]:
    seen: set[int] = set()
    queue = [error]
    while queue:
        current = queue.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        queue.extend(item for item in (current.__cause__, current.__context__) if item is not None)
        queue.extend(current.exceptions or ())


def format_error(error: BaseException):
    """The traceback the model sees: its own frames, the libraries it called in short, and every chained
    exception the same way."""
    summary = FORMAT_ERROR(error)
    for current in chain(summary):
        current.stack = trim(current.stack, outermost=current is summary)
    return "".join(summary.format())
