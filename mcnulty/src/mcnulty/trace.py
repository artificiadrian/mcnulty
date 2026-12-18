import json
from dataclasses import asdict
from datetime import UTC, datetime
from enum import StrEnum
from typing import TextIO

from mcnulty.model import TOOL, Reply, Request, latest
from mcnulty.providers import Model
from mcnulty.worker import Execution


class Event(StrEnum):
    START = "start"
    REQUEST = "request"
    RESPONSE = "response"
    TOOL_RESULT = "tool_result"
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
        tool=asdict(TOOL),
        task=task,
    )


def request(stream: TextIO, turn: int, sent: Request):
    """The request's new input. The rest of the conversation is in earlier events."""
    _, inputs = latest(sent.conversation)
    record(
        stream,
        turn,
        Event.REQUEST,
        input=[item.model_dump() for item in inputs],
        max_output_tokens=sent.max_output_tokens,
    )


def response(stream: TextIO, turn: int, reply: Reply, tokens: int, usd: float):
    record(
        stream,
        turn,
        Event.RESPONSE,
        id=reply.id,
        model=reply.model,
        output=[item.model_dump() for item in reply.output],
        usage=reply.usage.model_dump() if reply.usage else None,
        tokens=tokens,
        usd=usd,
    )


def result(stream: TextIO, turn: int, call_id: str, execution: Execution, seconds: float):
    record(
        stream,
        turn,
        Event.TOOL_RESULT,
        call_id=call_id,
        seconds=seconds,
        output=execution.output,
        exit_code=execution.exit_code,
        truncated=execution.truncated,
    )


def finish(stream: TextIO, turn: int, reason: StrEnum, tokens: int, usd: float, seconds: float):
    record(stream, turn, Event.FINISH, reason=reason, seconds=seconds, tokens=tokens, usd=usd)
