import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import TextIO

from mcnulty.model import TOOLS, Reply, Request, ToolName, latest
from mcnulty.providers import Model
from mcnulty.worker import Execution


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
    print(line, file=stream, flush=True)


def start(stream: TextIO, model: Model, instructions: str, task: str, limits: dict[str, object]):
    record(
        stream,
        0,
        Event.START,
        model=model.id,
        effort=model.effort,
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
    # Includes provider-specific fields of Reply and Usage subclasses.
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


def result(stream: TextIO, turn: int, call_id: str, tool: ToolName, execution: Execution, seconds: float):
    record(
        stream,
        turn,
        Event.TOOL_RESULT,
        call_id=call_id,
        tool=tool,
        seconds=seconds,
        output=execution.output,
        exit_code=execution.exit_code,
        truncated=execution.truncated,
    )


def finish(stream: TextIO, turn: int, reason: StrEnum, tokens: int, usd: float, seconds: float):
    record(stream, turn, Event.FINISH, reason=reason, seconds=seconds, tokens=tokens, usd=usd)
