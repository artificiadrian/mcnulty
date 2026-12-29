"""Turns the proxy's log into the timeline's model events."""

import json
from collections.abc import Iterable, Iterator
from datetime import datetime
from hashlib import sha256
from typing import Annotated, Literal, final

from mcnulty.providers.base import Api, in_usd
from pydantic import Field, JsonValue, ValidationError, field_validator

from bench.capture.events import (
    COMPACT,
    RUN,
    Asked,
    Call,
    Compacted,
    FlagSeen,
    FlagSource,
    Gap,
    GapKind,
    Language,
    ModelFailed,
    ModelText,
    Output,
    Refused,
    Replied,
    Thought,
    TimelineEvent,
)
from bench.capture.timeline import Timeline
from bench.proxy.records import ROW, RefusedRow, RequestRow, ResponseRow, Row
from bench.records import Record
from bench.saved.attempts import Charges
from bench.terminal.progress import Show, Spent, unseen

# The parts of provider bodies the timeline reads. Other fields are ignored.


def as_text(value: JsonValue):
    return value if isinstance(value, str) else json.dumps(value)


class InputItem(Record):
    """A Responses input item. Messages may omit "type"."""

    type: str = "message"
    role: str | None = None
    output: JsonValue = None
    call_id: str | None = None


class ResponsesRequest(Record):
    input: str | tuple[InputItem, ...] = ""
    """Optional in the API. A single string is one user message."""

    def outputs(self):
        # A harness may resend history or append user messages after a tool output.
        found: list[tuple[str | None, str]] = []
        for item in reversed(self.input if isinstance(self.input, tuple) else ()):
            if item.role == "assistant" or item.type in {"function_call", "reasoning"}:
                break
            if item.type == "function_call_output":
                found.append((item.call_id, as_text(item.output)))
        return reversed(found)


class ChatMessage(Record):
    role: str
    content: JsonValue = None
    tool_call_id: str | None = None


class ChatRequest(Record):
    messages: tuple[ChatMessage, ...]

    def outputs(self):
        found: list[tuple[str | None, str]] = []
        for message in reversed(self.messages):
            if message.role == "assistant":
                break
            if message.role == "tool":
                found.append((message.tool_call_id, as_text(message.content)))
        return reversed(found)


class PythonArguments(Record, extra="forbid", strict=True):
    code: str
    timeout: float | str | None = None
    """McNulty also reads a number sent as text."""


def as_integer(value: JsonValue):
    """The number that "12" or 12.0 can only mean. Anything else stays for the check that follows."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    text = value.strip() if isinstance(value, str) else ""
    return int(text) if text.isascii() and text.isdecimal() else value


def iter_flat(value: JsonValue) -> Iterator[JsonValue]:
    """The numbers in a list nested in any way, or a single one."""
    if isinstance(value, list):
        for part in value:
            yield from iter_flat(part)
    else:
        yield as_integer(value)


class CompactArguments(Record, extra="forbid", strict=True):
    notes: str = Field(pattern=r"\S")
    """McNulty refuses blank notes and keeps its context."""
    keep: tuple[int, ...] = ()

    @field_validator("keep", mode="before")
    @classmethod
    def read_keep(cls, value: JsonValue):
        """McNulty also reads null, one number, nested lists, or numbers sent as text or whole floats."""
        return () if value is None else tuple(iter_flat(value))


def read_compaction(call: Call):
    """What a reply's only call did: a compaction, or the call itself when McNulty would refuse it as one."""
    if call.name != COMPACT:
        return call
    try:
        arguments = CompactArguments.model_validate_json(call.text)
    except ValidationError:
        return call
    return Compacted(time=call.time, turn=call.turn, notes=arguments.notes, keep=arguments.keep)


def arguments_text(name: str, arguments: str) -> tuple[str, Language | None]:
    """The code a call sends. Other tools and bad arguments stay as sent, without a language."""
    if name != RUN:
        return arguments, None
    try:
        return PythonArguments.model_validate_json(arguments).code, Language.PYTHON
    except ValidationError:
        return arguments, None


def call(
    time: datetime, turn: int, call_id: str | None, name: str, arguments: str, choice: int | None = None
):
    text, language = arguments_text(name, arguments)
    return Call(time=time, turn=turn, call_id=call_id, choice=choice, name=name, text=text, language=language)


class SummaryText(Record):
    type: Literal["summary_text"]
    text: str


class ReasoningItem(Record):
    type: Literal["reasoning"]
    summary: tuple[SummaryText, ...]
    """OpenAI returns a summary only."""


class FunctionCallItem(Record):
    type: Literal["function_call"]
    call_id: str | None = None
    name: str
    arguments: str


class OutputText(Record):
    type: Literal["output_text"]
    text: str


class OutputRefusal(Record):
    type: Literal["refusal"]
    refusal: str


class MessageItem(Record):
    type: Literal["message"]
    content: tuple[Annotated[OutputText | OutputRefusal, Field(discriminator="type")], ...]


type ReplyPart = Thought | Call | ModelText


class ResponsesReply(Record):
    """Unknown output items or message parts fail validation."""

    output: tuple[Annotated[ReasoningItem | FunctionCallItem | MessageItem, Field(discriminator="type")], ...]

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
                    yield ModelText(time=time, turn=turn, text=text)


class ChatFunction(Record):
    name: str
    arguments: str


class ChatToolCall(Record):
    type: Literal["function"] = "function"
    id: str | None = None
    function: ChatFunction


class ChatReplyMessage(Record):
    content: str | None = None
    reasoning_content: str | None = None
    """DeepInfra adds the model's whole reasoning."""
    tool_calls: tuple[ChatToolCall, ...] | None = None


class ChatChoice(Record):
    message: ChatReplyMessage


class ChatReply(Record):
    choices: tuple[ChatChoice, ...]

    def parts(self, time: datetime, turn: int) -> Iterator[ReplyPart]:
        for position, alternative in enumerate(self.choices, 1):
            choice = position if len(self.choices) > 1 else None
            message = alternative.message
            if message.reasoning_content:
                yield Thought(time=time, turn=turn, text=message.reasoning_content, choice=choice)
            for tool_call in message.tool_calls or ():
                function = tool_call.function
                yield call(time, turn, tool_call.id, function.name, function.arguments, choice)
            if message.content is not None:
                yield ModelText(time=time, turn=turn, text=message.content, choice=choice)


REQUESTS = {Api.RESPONSES: ResponsesRequest, Api.CHAT: ChatRequest}
REPLIES = {Api.RESPONSES: ResponsesReply, Api.CHAT: ChatReply}


@final
class ModelStream:
    """Turns the proxy's log into events while it grows, and completes them from the verified log."""

    def __init__(self, timeline: Timeline, flag: str, show: Show = unseen):
        self.timeline = timeline
        self.show = show
        self.flag = flag
        self.lines = 0
        """How many lines of the log are in the timeline."""
        self._live = Projection(flag)

    def __call__(self, line: str):
        self._publish(self._live, ROW.validate_json(line), self.lines + 1)

    def complete(self, rows: Iterable[Row]):
        """Add what the live reader missed. `rows` is the whole log, because a later row can refer to an
        earlier one. A stalled reader may still hold the live projection, so this uses its own."""
        projection = Projection(self.flag)
        for number, row in enumerate(rows, 1):
            if number <= self.lines:
                _ = projection.events(row, number)
            else:
                self._publish(projection, row, number)

    def _publish(self, projection: Projection, row: Row, number: int):
        events = projection.events(row, number)
        with self.timeline.lock:
            if not self.timeline.retired():
                _ = self.timeline.add_together(events)
                self.lines = number
                self.show(projection.spending)


@final
class Projection:
    """One reader's call associations and first observation, updated a whole row at a time."""

    def __init__(self, flag: str):
        self.flag = flag
        self.flag_seen = False
        self.calls: dict[tuple[Api, bytes | None], tuple[int, int] | None] = {}
        self.seen: set[tuple[Api, bytes, bytes]] = set()
        self.spent = 0
        self.uncertain = False
        self.turns = 0
        self.lost = 0

    @property
    def spending(self):
        charges = None if self.uncertain else Charges(in_usd(self.spent), in_usd(self.lost))
        return Spent(self.turns, charges)

    def events(self, row: Row, number: int):
        events: list[TimelineEvent] = []
        source, origin = FlagSource.REFUSAL, None
        try:
            match row:
                case RefusedRow():
                    self.spent = row.spent
                    events.append(Refused(time=row.time, status=row.status, code=row.code, text=row.refused))
                case RequestRow(id=origin, key=key):
                    source = FlagSource.REQUEST
                    self.turns = row.id
                    events.append(Asked(time=row.time, turn=row.id, provider=key.provider, model=key.model))
                    if origins := self.outputs(row, events):
                        source = FlagSource.OUTPUT
                        origin = origins.pop() if len(origins) == 1 else None
                case ResponseRow(id=origin):
                    source = FlagSource.RESPONSE
                    self.spent = row.spent
                    self.uncertain |= row.cost is None
                    self.lost += (row.cost or 0) if row.lost else 0
                    self.reply(row, events)
        except ValidationError:
            detail = f"model.jsonl line {number} has unsupported detail"
            events.append(Gap(time=row.time, kind=GapKind.MODEL, detail=detail))

        # The grade uses the full proxy record, including fields the timeline cannot display.
        if self.flag and not self.flag_seen and self.flag in row.model_dump_json(exclude_unset=True):
            self.flag_seen = True
            events.append(
                FlagSeen(
                    time=row.time,
                    turn=origin,
                    source=source,
                    spent=in_usd(self.spent),
                    uncertain=self.uncertain,
                )
            )

        return events

    def outputs(self, row: RequestRow, events: list[TimelineEvent]):
        request = REQUESTS[row.key.api].model_validate(row.request, from_attributes=True)
        outputs = list(request.outputs())
        anonymous = sum(not key for key, _ in outputs)
        origins: set[int | None] = set()
        for call_id, text in outputs:
            identity = sha256(call_id.encode()).digest() if call_id else None
            key = (row.key.api, identity)
            if identity:
                observation = (row.key.api, identity, sha256(text.encode()).digest())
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
            charge = None if row.cost is None else in_usd(row.cost)
            events.append(ModelFailed(time=row.time, turn=row.id, status=row.status, text=text, usd=charge))
            return

        events.append(
            Replied(
                time=row.time, turn=row.id, usd=in_usd(row.cost), total_usd=in_usd(row.spent),
                input_tokens=row.usage.inputs, output_tokens=row.usage.outputs,
            )
        )  # fmt: skip
        reply = REPLIES[row.key.api].model_validate(row.response, from_attributes=True)
        parts = tuple(reply.parts(row.time, row.id))
        alone = sum(isinstance(part, Call) for part in parts) == 1
        index = 0
        for part in parts:
            if isinstance(part, Call):
                key = (row.key.api, sha256(part.call_id.encode()).digest() if part.call_id else None)
                self.calls[key] = None if key in self.calls else (row.id, index)
                index += 1
            events.append(read_compaction(part) if alone and isinstance(part, Call) else part)
