"""One timeline per run, `events.jsonl`, of everything Bench sees from outside the harness.

Each source below turns one program's output into events: the model proxy's log, the traffic recorder's
packets and Docker's own events. None of them asks the harness, so code in it cannot hide or change them.
"""

import json
import logging
import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock, Thread
from typing import Annotated, Literal

from catalog import Api
from pydantic import Field, JsonValue, ValidationError

from bench.docker import child_environment
from bench.events import (
    Answer,
    Asked,
    Call,
    Failed,
    FlagSeen,
    Loss,
    Output,
    Refused,
    Replied,
    Request,
    Sent,
    State,
    Thought,
    TimelineEvent,
)
from bench.proxy.records import ROW, RefusedRow, RequestRow, Row
from bench.suite import Model

logger = logging.getLogger(__name__)

BODY_CHARACTERS = 2000
# Control characters other than whitespace, and bytes that are not UTF-8, which decode to U+FFFD.
BINARY = re.compile("[^\t\n\r\x20-\x7e\x80-\ufffc\U00010000-\U0010ffff]+")
# A body below this share of text characters is binary and left out, unless it is a multipart upload,
# whose text parts are worth showing beside its files.
TEXT_SHARE = 0.9
# A scan can send far more requests than anyone reads, and bodies would make up most of the file.
BODIES = 2000
MAX_PENDING = 4096
TRAFFIC_FIELDS = (
    "frame.number", "ip.dst", "tcp.dstport", "http.request.method", "http.host", "http.request.uri",
    "http.response.code", "http.request_in", "http.time", "http.content_type", "http.file_data",
)  # fmt: skip


class Timeline:
    def __init__(self, path: Path):
        self.path = path
        self.lock = Lock()
        self.coverage: list[str] = []

    def add(self, event: TimelineEvent):
        line = event.model_dump_json()
        try:
            with self.lock, self.path.open("a", encoding="utf-8") as file:
                print(line, file=file)
        except OSError:
            if not self.coverage:
                self.coverage.append("events.jsonl append failed")

    def loss(self, text: str):
        logger.warning("%s", text)
        self.add(Loss(text=text))


FOLLOW_SECONDS = 1


@contextmanager
def follow(command: list[str], handle: Callable[[str], None], timeline: Timeline, copy: Path | None = None):
    """Observation must never hold up grading or cleanup."""
    source = copy.name if copy else command[1]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=child_environment(),
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except OSError:
        timeline.loss(f"{source} follower could not start")
        yield
        return

    def read():
        output = process.stdout
        assert output is not None  # noqa: S101 - PIPE always sets it
        with output:
            for number, line in enumerate(output, 1):
                if copy:
                    try:
                        with copy.open("a", encoding="utf-8") as file:
                            file.write(line)
                    except OSError:
                        timeline.loss(f"{source} line {number} copy failed")
                # A cut in a live stream can leave a partial record for final reconciliation.
                if line.endswith("\n"):
                    try:
                        handle(line)
                    except Exception:
                        timeline.loss(f"{source} line {number} unreadable")

    thread = Thread(target=read, daemon=True)
    thread.start()
    try:
        yield
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=FOLLOW_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=FOLLOW_SECONDS)
                timeline.loss(f"{source} follower did not stop")
        elif process.returncode or copy is None:
            timeline.loss(f"{source} follower exited early")
        thread.join(FOLLOW_SECONDS)
        if thread.is_alive():
            timeline.loss(f"{source} reader stalled")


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


def traffic_command(container: str, harness: str, image: str, ignored_address: str):
    """Record the harness's HTTP traffic from a container that shares only its network.

    Model calls, which go to `ignored_address`, are left out because the proxy records them.
    """
    fields = [part for field in TRAFFIC_FIELDS for part in ("-e", field)]
    return [
        "docker", "run", "--rm", "--name", container, "--network", f"container:{harness}", "--memory", "512m",
        "--cap-drop", "ALL", "--cap-add", "NET_RAW", "--cap-add", "NET_ADMIN", image,
        "-l", "-n", "-p", "-i", "any", "-f", f"tcp and not host {ignored_address}",
        # Forget old connections, or a long scan would fill the recorder's memory.
        "-M", "100000", "-Y", "http.request or http.response", "-T", "ek", *fields,
    ]  # fmt: skip


def body_text(raw: str, content_type: str):
    """The start of a body, with each run of binary bytes shown as [binary]. Empty for a binary body."""
    try:
        text = bytes.fromhex(raw[: 8 * BODY_CHARACTERS]).decode(errors="replace")
    except ValueError:
        return ""
    multipart = content_type.startswith("multipart/")
    if not multipart and len(BINARY.sub("", text)) < TEXT_SHARE * len(text):
        return ""
    return BINARY.sub("[binary]", text)[:BODY_CHARACTERS]


class Packet(Model):
    """A line of tshark's `-T ek` output. Index lines have no layers."""

    timestamp: int = 0
    layers: dict[str, list[str]] | None = None


def traffic_events(timeline: Timeline):
    """Handle the recorder's packets: one event per answered request."""
    requests: dict[str, tuple[Sent, bool]] = {}
    dropped = False
    count = 0

    def handle(line: str):
        nonlocal count, dropped
        packet = Packet.model_validate_json(line)
        layers = packet.layers
        if layers is None:
            return

        def first(name: str):
            return layers.get(name, [""])[0]

        time = datetime.fromtimestamp(packet.timestamp / 1000, UTC)
        # tshark sometimes separates the hex bytes with colons. Keep the full size even without a preview.
        raw = first("http_file_data").replace(":", "")
        size = len(raw) // 2
        content_type = first("http_content_type")
        if method := first("http_request_method"):
            host = first("http_host") or f"{first('ip_dst')}:{first('tcp_dstport')}"
            preview = count < BODIES
            count += 1
            if len(requests) >= MAX_PENDING:
                requests.pop(next(iter(requests)))
                if not dropped:
                    timeline.loss("traffic pending limit reached, request details dropped")
                    dropped = True
            sent = Sent(
                method=method,
                host=host,
                url=first("http_request_uri"),
                body=body_text(raw, content_type) if preview else "",
                bytes=size,
            )
            requests[first("frame_number")] = sent, preview
            return
        status = int(first("http_response_code"))
        if status < 200:
            return
        pending = requests.pop(first("http_request_in"), None)
        if pending:
            sent, preview = pending
        else:
            sent = None
            preview = count < BODIES
            count += 1
        body = body_text(raw, content_type) if preview else ""
        seconds = first("http_time")
        timeline.add(
            Request(
                time=time, sent=sent,
                status=status,
                ms=round(float(seconds) * 1000, 1) if seconds else None, type=content_type,
                received=body, received_bytes=size,
            )
        )  # fmt: skip

    return handle


TARGET_ACTIONS = {
    "die": ("stopped with exit code {code}", True),
    "oom": ("ran out of memory", True),
    "health_status: unhealthy": ("is unhealthy", True),
    "start": ("started", False),
    "health_status: healthy": ("is healthy", False),
}
"""Docker event actions of a task's services: what each says about the service, and whether it is an
incident. A filter on `health_status` gets both health actions."""


def target_command(project: str, since: datetime):
    filters = dict.fromkeys(action.partition(":")[0] for action in TARGET_ACTIONS)
    return [
        "docker", "events", "--since", str(since.timestamp()), "--format", "{{json .}}",
        "--filter", f"label=com.docker.compose.project={project}",
        *(part for name in filters for part in ("--filter", f"event={name}")),
    ]  # fmt: skip


class Actor(Model):
    attributes: dict[str, str] = Field(alias="Attributes")


class DockerEvent(Model):
    action: str = Field(alias="Action")
    actor: Actor = Field(alias="Actor")
    time_nano: int = Field(alias="timeNano")


def target_events(timeline: Timeline, incidents: list[str]):
    """Handle Docker's events for the task's services, which are all up when the harness starts."""

    def handle(line: str):
        row = DockerEvent.model_validate_json(line)
        attributes = row.actor.attributes
        service = attributes["com.docker.compose.service"]
        if (action := TARGET_ACTIONS.get(row.action)) is None:
            return
        text, bad = action
        state = text.format(code=attributes.get("exitCode"))
        if bad:
            incidents.append(f"{service} {state}")
        timeline.add(
            State(time=datetime.fromtimestamp(row.time_nano / 1e9, UTC), service=service, text=state, bad=bad)
        )

    return handle
