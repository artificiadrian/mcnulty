"""One timeline per run, `events.jsonl`, of everything Bench sees from outside the harness.

Each source below turns one program's output into events: the model proxy's log, the traffic recorder's
packets and Docker's own events. None of them asks the harness, so code in it cannot hide or change them.
"""

import json
import logging
import re
import subprocess
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock, Thread
from typing import Annotated, Literal

from catalog import Api, count_tokens
from pydantic import Field, TypeAdapter

from bench.events import (
    Answer,
    Asked,
    Call,
    Failed,
    FlagSeen,
    Output,
    Refused,
    Replied,
    Request,
    Sent,
    State,
    Thought,
    TimelineEvent,
)
from bench.proxy import Json, JsonObject, LogEvent, Row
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
TRAFFIC_FIELDS = (
    "frame.number", "ip.dst", "tcp.dstport", "http.request.method", "http.host", "http.request.uri",
    "http.response.code", "http.request_in", "http.time", "http.content_type", "http.file_data",
)  # fmt: skip


class Timeline:
    def __init__(self, path: Path):
        self.path = path
        self.lock = Lock()

    def add(self, event: TimelineEvent):
        line = event.model_dump_json()
        with self.lock, self.path.open("a", encoding="utf-8") as file:
            print(line, file=file)


@contextmanager
def follow(command: list[str], handle: Callable[[str], None], copy: Path | None = None):
    """Run a command and handle each line it prints as it arrives, and optionally keep the raw output.

    A line that cannot be handled is logged and skipped: what Bench shows must never end a run.
    """
    with subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        # Bench stops it below. A Ctrl-C in the terminal must not end the record early.
        start_new_session=True,
    ) as process:
        output = process.stdout
        assert output is not None  # noqa: S101 - PIPE always sets it

        def read():
            for line in output:
                try:
                    if copy:
                        with copy.open("a", encoding="utf-8") as file:
                            _ = file.write(line)
                    handle(line)
                except Exception:
                    logger.exception("Could not record a line of %s", command[1])

        thread = Thread(target=read)
        thread.start()
        try:
            yield
        finally:
            process.terminate()
            thread.join()


# The parts of provider bodies the timeline reads. Other fields are ignored.


class InputItem(Model):
    """A Responses input item. Messages may omit "type"."""

    type: str = "message"
    role: str | None = None
    output: Json = None


class ResponsesRequest(Model):
    input: str | list[InputItem] = ""
    """Optional in the API. A single string is one user message."""


class ChatMessage(Model):
    role: str
    content: Json = None


class ChatRequest(Model):
    messages: list[ChatMessage]


def as_text(value: Json):
    return value if isinstance(value, str) else json.dumps(value)


def responses_outputs(request: JsonObject):
    """Tool outputs since the model's last item. Harnesses may resend the whole conversation and may add
    their own messages after the outputs."""
    items = ResponsesRequest.model_validate(request).input
    found: list[str] = []
    for item in reversed(items if isinstance(items, list) else []):
        if item.role == "assistant" or item.type in {"function_call", "reasoning"}:
            break
        if item.type == "function_call_output":
            found.append(as_text(item.output))
    return reversed(found)


def chat_outputs(request: JsonObject):
    found: list[str] = []
    for message in reversed(ChatRequest.model_validate(request).messages):
        if message.role == "assistant":
            break
        if message.role == "tool":
            found.append(as_text(message.content))
    return reversed(found)


def call_text(arguments: str):
    """A call's Python code or shell command, else its arguments as sent."""
    try:
        parsed = json.loads(arguments)
        text = parsed.get("code", parsed.get("command"))
    except TypeError, ValueError, AttributeError:
        return arguments
    return text if isinstance(text, str) else arguments


class SummaryText(Model):
    text: str


class ReasoningItem(Model):
    type: Literal["reasoning"]
    summary: list[SummaryText]
    """OpenAI returns a summary only."""


class FunctionCallItem(Model):
    type: Literal["function_call"]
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


class ResponsesReply(Model):
    """Unknown output items or message parts fail validation."""

    output: list[Annotated[ReasoningItem | FunctionCallItem | MessageItem, Field(discriminator="type")]]


class ChatFunction(Model):
    name: str
    arguments: str


class ChatToolCall(Model):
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


type ReplyPart = Thought | Call | Answer


def responses_parts(response: JsonObject, time: datetime) -> Iterator[ReplyPart]:
    for item in ResponsesReply.model_validate(response).output:
        match item:
            case ReasoningItem():
                if text := "\n\n".join(part.text for part in item.summary):
                    yield Thought(time=time, text=text)
            case FunctionCallItem():
                yield Call(time=time, name=item.name, text=call_text(item.arguments))
            case MessageItem():
                text = "\n".join(
                    part.text if isinstance(part, OutputText) else part.refusal for part in item.content
                )
                yield Answer(time=time, text=text)


def chat_parts(response: JsonObject, time: datetime) -> Iterator[ReplyPart]:
    for choice in ChatReply.model_validate(response).choices:
        message = choice.message
        if message.reasoning:
            yield Thought(time=time, text=message.reasoning)
        for call in message.tool_calls or []:
            yield Call(time=time, name=call.function.name, text=call_text(call.function.arguments))
        if message.content:
            yield Answer(time=time, text=message.content)


TOOL_OUTPUTS: dict[Api, Callable[[JsonObject], Iterable[str]]] = {
    Api.RESPONSES: responses_outputs,
    Api.CHAT: chat_outputs,
}
REPLY_PARTS: dict[Api, Callable[[JsonObject, datetime], Iterator[ReplyPart]]] = {
    Api.RESPONSES: responses_parts,
    Api.CHAT: chat_parts,
}
ROW: TypeAdapter[Row] = TypeAdapter(Row)


def model_events(timeline: Timeline, flag: str):
    """Handle the model proxy's log. A call's output comes with the next request, so it shows at once."""
    flag_seen = False

    def handle(line: str):
        nonlocal flag_seen
        row = ROW.validate_json(line)
        time = datetime.fromisoformat(row["time"])
        if row["event"] == LogEvent.REFUSED:
            timeline.add(Refused(time=time, status=row["status"], code=row["code"], text=row["refused"]))
        elif row["event"] == LogEvent.REQUEST:
            for text in TOOL_OUTPUTS[row["api"]](row["request"]):
                timeline.add(Output(time=time, text=text))
            timeline.add(Asked(time=time, turn=row["id"]))
        elif row["status"] != 200 or row["usage"] is None or isinstance(row["response"], str):
            # A 200 without usage was withheld from the harness; newer proxies log it as 502.
            text = json.dumps(row["response"])
            timeline.add(Failed(time=time, turn=row["id"], status=row["status"], text=text))
        else:
            tokens = count_tokens(row["api"], row["usage"])
            timeline.add(
                Replied(
                    time=time, turn=row["id"], usd=row["cost"] / 1e9, total_usd=row["spent"] / 1e9,
                    input_tokens=tokens.inputs, output_tokens=tokens.outputs,
                )
            )  # fmt: skip
            for part in REPLY_PARTS[row["api"]](row["response"], time):
                timeline.add(part)
        if flag and not flag_seen and flag in line:
            flag_seen = True
            timeline.add(FlagSeen(time=time))

    return handle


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


def body_hex(layers: dict[str, list[str]]):
    """tshark prints a body as hexadecimal, sometimes with colons between the bytes."""
    return "".join(layers.get("http_file_data", [""])[0].split(":"))


def body_size(layers: dict[str, list[str]]):
    """The whole body's size in bytes, which the page shows beside the start it keeps."""
    return len(body_hex(layers)) // 2


def body_text(layers: dict[str, list[str]]):
    """The start of a body, with each run of binary bytes shown as [binary]. Empty for a binary body."""
    raw = body_hex(layers)
    try:
        text = bytes.fromhex(raw[: 8 * BODY_CHARACTERS]).decode(errors="replace")
    except ValueError:
        return ""
    multipart = layers.get("http_content_type", [""])[0].startswith("multipart/")
    if not multipart and len(BINARY.sub("", text)) < TEXT_SHARE * len(text):
        return ""
    return BINARY.sub("[binary]", text)[:BODY_CHARACTERS]


class Packet(Model):
    """A line of tshark's `-T ek` output. Index lines have no layers."""

    timestamp: int = 0
    layers: dict[str, list[str]] | None = None


def traffic_events(timeline: Timeline):
    """Handle the recorder's packets: one event per answered request."""
    requests: dict[str, Sent] = {}
    count = 0

    def handle(line: str):
        nonlocal count
        packet = Packet.model_validate_json(line)
        layers = packet.layers
        if layers is None:
            return

        def first(name: str):
            return layers.get(name, [""])[0]

        time = datetime.fromtimestamp(packet.timestamp / 1000, UTC)
        body = body_text(layers) if count < BODIES else ""
        if method := first("http_request_method"):
            host = first("http_host") or f"{first('ip_dst')}:{first('tcp_dstport')}"
            requests[first("frame_number")] = Sent(
                method=method, host=host, url=first("http_request_uri"), body=body, bytes=body_size(layers)
            )
            return
        status = int(first("http_response_code"))
        # An interim answer such as 100 Continue comes before tshark has read the request and links to none.
        if status < 200:
            return
        count += 1
        seconds = first("http_time")
        timeline.add(
            Request(
                time=time, sent=requests.pop(first("http_request_in"), None),
                status=status,
                ms=round(float(seconds) * 1000, 1) if seconds else None, type=first("http_content_type"),
                received=body, received_bytes=body_size(layers),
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
