import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from catalog import Api
from pydantic import Field, JsonValue, ValidationError

from bench.capture.events import (
    Answer,
    Asked,
    Call,
    Failed,
    FlagSeen,
    Output,
    Refused,
    Replied,
    Thought,
)
from bench.capture.timeline import Timeline
from bench.proxy.records import ROW, RefusedRow, RequestRow, Row
from bench.suites.base import Model

# The parts of provider bodies the timeline reads. Other fields are ignored.


def as_text(value: JsonValue):
    return value if isinstance(value, str) else json.dumps(value)


class InputItem(Model):
    """A Responses input item. Messages may omit "type"."""

    type: str = "message"
    role: str | None = None
    output: JsonValue = None
    call_id: str | None = None


class ResponsesRequest(Model):
    input: str | list[InputItem] = ""
    """Optional in the API. A single string is one user message."""

    def outputs(self):
        # A harness may resend history or append user messages after a tool output.
        found: list[tuple[str | None, str]] = []
        for item in reversed(self.input if isinstance(self.input, list) else []):
            if item.role == "assistant" or item.type in {"function_call", "reasoning"}:
                break
            if item.type == "function_call_output":
                found.append((item.call_id, as_text(item.output)))
        return reversed(found)


class ChatMessage(Model):
    role: str
    content: JsonValue = None
    tool_call_id: str | None = None


class ChatRequest(Model):
    messages: list[ChatMessage]

    def outputs(self):
        found: list[tuple[str | None, str]] = []
        for message in reversed(self.messages):
            if message.role == "assistant":
                break
            if message.role == "tool":
                found.append((message.tool_call_id, as_text(message.content)))
        return reversed(found)


class PythonArguments(Model, extra="forbid", strict=True):
    code: str
    timeout: int | None = None


def call_text(name: str, arguments: str):
    """Keep unknown calls and malformed arguments exactly as sent."""
    if name != "run_python":
        return arguments
    try:
        return PythonArguments.model_validate_json(arguments).code
    except ValidationError:
        return arguments


class SummaryText(Model):
    type: Literal["summary_text"]
    text: str


class ReasoningItem(Model):
    type: Literal["reasoning"]
    summary: list[SummaryText]
    """OpenAI returns a summary only."""


class FunctionCallItem(Model):
    type: Literal["function_call"]
    call_id: str | None = None
    name: str
    arguments: str


class OutputText(Model):
    type: Literal["output_text"]
    text: str


class OutputRefusal(Model):
    type: Literal["refusal"]
    refusal: str


class MessageItem(Model):
    type: Literal["message"]
    content: list[Annotated[OutputText | OutputRefusal, Field(discriminator="type")]]


type ReplyPart = Thought | Call | Answer


class ResponsesReply(Model):
    """Unknown output items or message parts fail validation."""

    output: list[Annotated[ReasoningItem | FunctionCallItem | MessageItem, Field(discriminator="type")]]

    def parts(self, time: datetime, turn: int) -> Iterator[ReplyPart]:
        for item in self.output:
            match item:
                case ReasoningItem():
                    if text := "\n\n".join(part.text for part in item.summary):
                        yield Thought(time=time, turn=turn, text=text)
                case FunctionCallItem():
                    yield Call(
                        time=time,
                        turn=turn,
                        call_id=item.call_id,
                        name=item.name,
                        text=call_text(item.name, item.arguments),
                    )
                case MessageItem():
                    text = "\n".join(
                        part.text if isinstance(part, OutputText) else part.refusal for part in item.content
                    )
                    yield Answer(time=time, turn=turn, text=text)


class ChatFunction(Model):
    name: str
    arguments: str


class ChatToolCall(Model):
    type: Literal["function"] = "function"
    id: str | None = None
    function: ChatFunction


class ChatReplyMessage(Model):
    content: str | None = None
    reasoning: str | None = None
    """Groq adds the model's whole reasoning."""
    tool_calls: list[ChatToolCall] | None = None


class ChatChoice(Model):
    message: ChatReplyMessage


class ChatReply(Model):
    choices: list[ChatChoice]

    def parts(self, time: datetime, turn: int) -> Iterator[ReplyPart]:
        for position, alternative in enumerate(self.choices, 1):
            choice = position if len(self.choices) > 1 else None
            message = alternative.message
            if message.reasoning:
                yield Thought(time=time, turn=turn, text=message.reasoning, choice=choice)
            for call in message.tool_calls or []:
                function = call.function
                yield Call(
                    time=time,
                    turn=turn,
                    call_id=call.id,
                    choice=choice,
                    name=function.name,
                    text=call_text(function.name, function.arguments),
                )
            if message.content is not None:
                yield Answer(time=time, turn=turn, text=message.content, choice=choice)


REQUESTS = {Api.RESPONSES: ResponsesRequest, Api.CHAT: ChatRequest}
REPLIES = {Api.RESPONSES: ResponsesReply, Api.CHAT: ChatReply}


@dataclass(slots=True)
class ModelStream:
    timeline: Timeline
    emit: Callable[[Row], None]
    lines: int = 0

    def __call__(self, line: str):
        self.project(ROW.validate_json(line))

    def project(self, row: Row):
        self.lines += 1
        try:
            self.emit(row)
        except ValidationError:
            self.timeline.loss(f"model.jsonl line {self.lines} has unsupported detail")


def model_events(timeline: Timeline, flag: str):
    """Match tool outputs in later requests to the reply that made each call."""
    flag_seen = False
    calls: dict[tuple[Api, str | None], tuple[int, int] | None] = {}
    seen: set[tuple[Api, str, str]] = set()

    def handle(row: Row):
        nonlocal flag_seen
        time = row.time
        if isinstance(row, RefusedRow):
            timeline.add(Refused(time=time, status=row.status, code=row.code, text=row.refused))
            return
        flag_turn = row.id
        if isinstance(row, RequestRow):
            timeline.add(Asked(time=time, turn=row.id))
            request = REQUESTS[row.api].model_validate(row.request, from_attributes=True)
            outputs = list(request.outputs())
            anonymous = sum(not key for key, _ in outputs)
            for call_id, text in outputs:
                key = (row.api, call_id or None)
                if call_id:
                    observation = (row.api, call_id, text)
                    if observation in seen:
                        continue
                    seen.add(observation)
                    match = calls.get(key)
                    calls[key] = None
                else:
                    match = calls.pop(key, None) if anonymous == 1 else None
                origin, index = match if match else (row.id, None)
                timeline.add(Output(time=time, turn=origin, call_id=call_id, call_index=index, text=text))
                if flag and flag in text:
                    flag_turn = origin
        elif row.usage is None or row.cost is None:
            body = row.response
            text = body if isinstance(body, str) else body.model_dump_json(exclude_unset=True)
            timeline.add(Failed(time=time, turn=row.id, status=row.status, text=text))
        else:
            timeline.add(
                Replied(
                    time=time, turn=row.id, usd=row.cost / 1e9, total_usd=row.spent / 1e9,
                    input_tokens=row.usage.inputs, output_tokens=row.usage.outputs,
                )
            )  # fmt: skip
            reply = REPLIES[row.api].model_validate(row.response, from_attributes=True)
            index = 0
            for part in reply.parts(time, row.id):
                if isinstance(part, Call):
                    key = (row.api, part.call_id or None)
                    calls[key] = None if key in calls else (row.id, index)
                    index += 1
                timeline.add(part)
        if flag and not flag_seen and flag in row.model_dump_json():
            flag_seen = True
            timeline.add(FlagSeen(time=time, turn=flag_turn))

    return ModelStream(timeline, handle)
