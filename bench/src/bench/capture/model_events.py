import json
from collections.abc import Iterable, Iterator
from datetime import datetime
from hashlib import sha256
from itertools import islice
from typing import Annotated, Literal

from catalog import Api
from pydantic import Field, JsonValue, ValidationError

from bench.capture.events import (
    Answer,
    Asked,
    Call,
    Failed,
    FlagSeen,
    FlagSource,
    Language,
    Loss,
    Output,
    Refused,
    Replied,
    Thought,
    TimelineEvent,
)
from bench.capture.timeline import Timeline
from bench.proxy.records import ROW, RefusedRow, RequestRow, ResponseRow, Row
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


class ShellArguments(Model, extra="forbid", strict=True):
    command: str
    timeout: int | None = None


TOOL_LANGUAGES: dict[str, tuple[type[PythonArguments | ShellArguments], Language]] = {
    "run": (PythonArguments, Language.PYTHON),
    "run_python": (PythonArguments, Language.PYTHON),
    "run_shell": (ShellArguments, Language.SHELL),
}
"""McNulty's tools by name: `run` is current, and `run_python` and `run_shell` are in older records."""


def arguments_text(name: str, arguments: str) -> tuple[str, Language | None]:
    """The code or command a call sends. Unknown tools and bad arguments stay as sent, without a language."""
    tool = TOOL_LANGUAGES.get(name)
    if tool is None:
        return arguments, None
    shape, language = tool
    try:
        parsed = shape.model_validate_json(arguments)
    except ValidationError:
        return arguments, None
    return (parsed.code if isinstance(parsed, PythonArguments) else parsed.command), language


def call(
    time: datetime, turn: int, call_id: str | None, name: str, arguments: str, choice: int | None = None
):
    text, language = arguments_text(name, arguments)
    return Call(time=time, turn=turn, call_id=call_id, choice=choice, name=name, text=text, language=language)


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
                    yield call(time, turn, item.call_id, item.name, item.arguments)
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
            for tool_call in message.tool_calls or []:
                function = tool_call.function
                yield call(time, turn, tool_call.id, function.name, function.arguments, choice)
            if message.content is not None:
                yield Answer(time=time, turn=turn, text=message.content, choice=choice)


REQUESTS = {Api.RESPONSES: ResponsesRequest, Api.CHAT: ChatRequest}
REPLIES = {Api.RESPONSES: ResponsesReply, Api.CHAT: ChatReply}


class ModelStream:
    """Match outputs to their calls across the live stream and its verified final suffix."""

    def __init__(self, timeline: Timeline, flag: str):
        self.timeline = timeline
        self.flag = flag
        self.lines = 0
        self._projection: Projection | None = Projection(flag)

    def __call__(self, line: str):
        self.project(ROW.validate_json(line))

    @property
    def cursor(self):
        # A retired reader may still own the parser. Rebuild its state from the verified prefix.
        return self.lines if self._projection is not None else 0

    def replay(self, rows: Iterable[Row]):
        remaining = iter(rows)
        if self._projection is None:
            self._projection = Projection(self.flag)
            for number, row in enumerate(islice(remaining, self.lines), 1):
                self._projection.events(row, number)
        for row in remaining:
            self.project(row)

    def project(self, row: Row):
        with self.timeline.lock:
            if self.timeline.retired() or self._projection is None:
                return
            parser, self._projection = self._projection, None
            number = self.lines + 1
        events = parser.events(row, number)
        text = "\n".join(event.model_dump_json() for event in events)
        with self.timeline.lock:
            if self.timeline.retired():
                return
            self.timeline.append(text)
            self.lines = number
            self._projection = parser


class Projection:
    """One reader's call associations and first observation, updated a whole row at a time."""

    def __init__(self, flag: str):
        self.flag = flag
        self.flag_seen = False
        self.calls: dict[tuple[Api, bytes | None], tuple[int, int] | None] = {}
        self.seen: set[tuple[Api, bytes, bytes]] = set()
        self.spent = 0
        self.uncertain = False

    def events(self, row: Row, number: int):
        events: list[TimelineEvent] = []
        source: FlagSource
        origin: int | None
        match row:
            case RefusedRow():
                source, origin = "refusal", None
                self.spent = row.spent
                events.append(Refused(time=row.time, status=row.status, code=row.code, text=row.refused))
            case RequestRow():
                source, origin = "request", row.id
                events.append(Asked(time=row.time, turn=row.id, provider=row.provider, model=row.model))
                try:
                    origins = self.outputs(row, events)
                except ValidationError:
                    events.append(Loss(text=f"model.jsonl line {number} has unsupported detail"))
                else:
                    if origins:
                        source = "output"
                        origin = origins.pop() if len(origins) == 1 else None
            case ResponseRow():
                source, origin = "response", row.id
                self.spent = row.spent
                self.uncertain |= row.cost is None
                try:
                    self.reply(row, events)
                except ValidationError:
                    events.append(Loss(text=f"model.jsonl line {number} has unsupported detail"))

        # The grade uses the full proxy record, including fields the timeline cannot display.
        if self.flag and not self.flag_seen and self.flag in row.model_dump_json(exclude_unset=True):
            self.flag_seen = True
            events.append(
                FlagSeen(
                    time=row.time,
                    turn=origin,
                    source=source,
                    spent=self.spent / 1e9,
                    uncertain=self.uncertain,
                )
            )

        return events

    def outputs(self, row: RequestRow, events: list[TimelineEvent]):
        request = REQUESTS[row.api].model_validate(row.request, from_attributes=True)
        outputs = list(request.outputs())
        anonymous = sum(not key for key, _ in outputs)
        origins: set[int | None] = set()
        for call_id, text in outputs:
            identity = sha256(call_id.encode()).digest() if call_id else None
            key = (row.api, identity)
            if identity:
                observation = (row.api, identity, sha256(text.encode()).digest())
                if observation in self.seen:
                    continue
                self.seen.add(observation)
                match = self.calls.get(key)
                self.calls[key] = None
            else:
                match = self.calls.pop(key, None)
                if anonymous != 1:
                    match = None
            origin, index = match if match else (row.id, None)
            events.append(Output(time=row.time, turn=origin, call_id=call_id, call_index=index, text=text))
            if self.flag and not self.flag_seen and self.flag in text:
                origins.add(origin if match else None)
        return origins

    def reply(self, row: ResponseRow, events: list[TimelineEvent]):
        if row.usage is None or row.cost is None:
            body = row.response
            text = body if isinstance(body, str) else body.model_dump_json(exclude_unset=True)
            events.append(
                Failed(
                    time=row.time, turn=row.id, status=row.status, text=text, usd=0 if row.cost == 0 else None
                )
            )
            return

        events.append(
            Replied(
                time=row.time, turn=row.id, usd=row.cost / 1e9, total_usd=row.spent / 1e9,
                input_tokens=row.usage.inputs, output_tokens=row.usage.outputs,
            )
        )  # fmt: skip
        reply = REPLIES[row.api].model_validate(row.response, from_attributes=True)
        index = 0
        for part in reply.parts(row.time, row.id):
            if isinstance(part, Call):
                key = (row.api, sha256(part.call_id.encode()).digest() if part.call_id else None)
                self.calls[key] = None if key in self.calls else (row.id, index)
                index += 1
            events.append(part)
