import json
import os
import secrets
from contextlib import contextmanager, suppress
from dataclasses import asdict
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TextIO

from mcnulty.model import Reply, Request, StopReason, latest
from mcnulty.providers.selection import Selection
from mcnulty.tool import RUN
from mcnulty.worker import Loss


class Event(StrEnum):
    START = "start"
    REQUEST = "request"
    RESPONSE = "response"
    TOOL_RESULT = "tool_result"
    REJECTED = "rejected"
    FINISH = "finish"


def record(stream: TextIO, turn: int, event: Event, **data: object):
    row = dict(time=datetime.now(UTC).isoformat(), turn=turn, event=event, **data)
    line = json.dumps(row, ensure_ascii=False)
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


def start(
    stream: TextIO,
    selection: Selection,
    instructions: str,
    task: str,
    limits: dict[str, object],
    compact_at: int,
):
    record(
        stream,
        0,
        Event.START,
        model=selection.id,
        effort=selection.effort,
        limits=limits,
        compact_at=compact_at,
        instructions=instructions,
        tools=[asdict(RUN)],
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
    seconds: float,
    output: str,
    exit_code: int,
    truncated: bool = False,
    loss: Loss | None = None,
):
    """`loss` says why the call lost the interpreter, and is left out when it did not."""
    record(
        stream,
        turn,
        Event.TOOL_RESULT,
        call_id=call_id,
        tool=RUN.name,
        seconds=seconds,
        output=output,
        exit_code=exit_code,
        truncated=truncated,
        **({"loss": asdict(loss)} if loss else {}),
    )


def finish(stream: TextIO, turn: int, reason: StopReason, tokens: int, usd: float, seconds: float):
    record(stream, turn, Event.FINISH, reason=reason, seconds=seconds, tokens=tokens, usd=usd)
