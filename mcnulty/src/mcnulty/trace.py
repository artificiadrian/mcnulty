import json
import os
import secrets
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TextIO

from mcnulty.model import TOOLS, Reply, Request, ToolName, latest
from mcnulty.providers.selection import Selection


class Event(StrEnum):
    START = "start"
    REQUEST = "request"
    RESPONSE = "response"
    TOOL_RESULT = "tool_result"
    REJECTED = "rejected"
    FINISH = "finish"


def format_event(time: datetime, turn: int, event: Event, **data: object):
    row = dict(time=time.isoformat(), turn=turn, event=event, **data)
    return json.dumps(row, ensure_ascii=False)


def record(stream: TextIO, turn: int, event: Event, **data: object):
    line = format_event(datetime.now(UTC), turn, event, **data)
    # A full disk loses the line, not the run.
    with suppress(OSError):
        print(line, file=stream, flush=True)


def restore(stream: TextIO, path: Path):
    """Write the trace back to `path` when model code deleted or replaced its file during the run. The
    stream must be open for reading too."""
    with suppress(OSError):
        if os.fstat(stream.fileno()).st_nlink:
            return
        _ = stream.seek(0)
        temporary = path.with_name(f".trace-{secrets.token_hex(16)}")
        with temporary.open("x", encoding="utf-8") as copy:
            _ = copy.write(stream.read())
        _ = temporary.replace(path)


@contextmanager
def opened(path: Path):
    """A new trace at `path`, restored and closed at the end."""
    stream = path.open("x+", encoding="utf-8")
    try:
        yield stream
    finally:
        restore(stream, path)
        # Closing writes again what a full disk refused.
        with suppress(OSError):
            stream.close()


def start(stream: TextIO, selection: Selection, instructions: str, task: str, limits: dict[str, object]):
    record(
        stream,
        0,
        Event.START,
        model=selection.id,
        effort=selection.effort,
        limits=limits,
        instructions=instructions,
        tools=[
            {"name": tool.name, "description": tool.description, "parameters": tool.parameters}
            for tool in TOOLS
        ],
        task=task,
    )


def request(stream: TextIO, turn: int, sent: Request):
    """Records only inputs added since the last reply."""
    _, inputs = latest(sent.conversation)
    record(
        stream,
        turn,
        Event.REQUEST,
        input=[item.model_dump() for item in inputs],
        max_output_tokens=sent.max_output_tokens,
    )


def response(stream: TextIO, turn: int, reply: Reply, tokens: int, usd: float):
    # `details` is declared as a plain BaseModel, so without `serialize_as_any` its fields would be dropped.
    fields: dict[str, object] = reply.model_dump(mode="json", exclude={"result"}, serialize_as_any=True)
    record(
        stream,
        turn,
        Event.RESPONSE,
        **fields,
        tokens=tokens,
        usd=usd,
    )


def rejected(stream: TextIO, turn: int, message: str):
    record(stream, turn, Event.REJECTED, message=message)


def result(
    stream: TextIO,
    turn: int,
    call_id: str,
    tool: ToolName,
    seconds: float,
    output: str,
    exit_code: int,
    truncated: bool = False,
):
    record(
        stream,
        turn,
        Event.TOOL_RESULT,
        call_id=call_id,
        tool=tool,
        seconds=seconds,
        output=output,
        exit_code=exit_code,
        truncated=truncated,
    )


def finish(stream: TextIO, turn: int, reason: StrEnum, tokens: int, usd: float, seconds: float):
    record(stream, turn, Event.FINISH, reason=reason, seconds=seconds, tokens=tokens, usd=usd)
