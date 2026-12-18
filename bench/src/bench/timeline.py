"""One timeline per run, `events.jsonl`, of everything Bench sees from outside the harness.

Each source below turns one program's output into events: the model proxy's log, the traffic recorder's
packets and Docker's own events. None of them asks the harness, so code in it cannot hide or change them.
"""

import json
import logging
import subprocess
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from threading import Lock, Thread
from typing import Any

from bench.proxy import Api, LogEvent, Row, count_tokens

logger = logging.getLogger(__name__)

BODY_CHARACTERS = 2000
# A scan can send far more requests than anyone reads, and bodies would make up most of the file.
BODIES = 2000
TRAFFIC_FIELDS = (
    "frame.number", "ip.dst", "tcp.dstport", "http.request.method", "http.host", "http.request.uri",
    "http.response.code", "http.request_in", "http.time", "http.content_type", "http.file_data",
)  # fmt: skip


class Source(StrEnum):
    BENCH = "bench"
    MODEL = "model"
    CODE = "code"
    WEB = "web"
    TARGET = "target"


class Kind(StrEnum):
    PREPARING = "preparing"
    SERVICES_READY = "services_ready"
    HARNESS_STARTED = "harness_started"
    HARNESS_ENDED = "harness_ended"
    FINISHED = "finished"
    FLAG_SEEN = "flag_seen"
    ASKED = "asked"
    REPLIED = "replied"
    THOUGHT = "thought"
    ANSWER = "answer"
    FAILED = "failed"
    REFUSED = "refused"
    CALL = "call"
    OUTPUT = "output"
    REQUEST = "request"
    STATE = "state"


class Timeline:
    def __init__(self, path: Path):
        self.path = path
        self.lock = Lock()

    def add(self, source: Source, kind: Kind, time: datetime | None = None, **data: object):
        moment = (time or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="milliseconds")
        line = json.dumps({"time": moment, "source": source, "kind": kind, **data})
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


def new_outputs(
    items: list[dict[str, Any]],
    output: Callable[[dict[str, Any]], object | None],
    from_model: Callable[[dict[str, Any]], bool],
):
    """Tool outputs since the model's last item. Harnesses may resend the whole conversation and may add
    their own messages after the outputs."""
    found: list[str] = []
    for item in reversed(items):
        if from_model(item):
            break
        if (text := output(item)) is not None:
            found.append(text if isinstance(text, str) else json.dumps(text))
    return reversed(found)


def responses_outputs(request: dict[str, Any]):
    items = request.get("input")
    # Input may also be a single string. Messages may omit "type".
    return new_outputs(
        items if isinstance(items, list) else [],
        lambda item: item["output"] if item.get("type") == "function_call_output" else None,
        lambda item: item.get("role") == "assistant" or item.get("type") in {"function_call", "reasoning"},
    )


def chat_outputs(request: dict[str, Any]):
    return new_outputs(
        request["messages"],
        lambda message: message["content"] if message["role"] == "tool" else None,
        lambda message: message["role"] == "assistant",
    )


def call_text(arguments: str):
    """The code of a call that has some, else its arguments as sent."""
    try:
        code = json.loads(arguments)["code"]
    except KeyError, TypeError, ValueError:
        return arguments
    return code if isinstance(code, str) else arguments


def responses_parts(response: dict[str, Any]) -> Iterator[tuple[Source, Kind, dict[str, object]]]:
    for item in response["output"]:
        match item["type"]:
            case "reasoning":
                # OpenAI returns a summary only.
                if text := "\n\n".join(part["text"] for part in item["summary"]):
                    yield Source.MODEL, Kind.THOUGHT, {"text": text}
            case "function_call":
                yield Source.CODE, Kind.CALL, {"name": item["name"], "text": call_text(item["arguments"])}
            case "message":
                text = "\n".join(message_part(part) for part in item["content"])
                yield Source.MODEL, Kind.ANSWER, {"text": text}
            case other:
                message = f"unknown Responses output item {other!r}"
                raise ValueError(message)


def message_part(part: dict[str, Any]) -> str:
    match part["type"]:
        case "output_text":
            return part["text"]
        case "refusal":
            return part["refusal"]
        case other:
            message = f"unknown Responses message part {other!r}"
            raise ValueError(message)


def chat_parts(response: dict[str, Any]) -> Iterator[tuple[Source, Kind, dict[str, object]]]:
    for choice in response["choices"]:
        message = choice["message"]
        # Groq adds the model's whole reasoning to the message. Each of these fields is optional or null.
        if text := message.get("reasoning"):
            yield Source.MODEL, Kind.THOUGHT, {"text": text}
        for call in message.get("tool_calls") or []:
            function = call["function"]
            yield Source.CODE, Kind.CALL, {"name": function["name"], "text": call_text(function["arguments"])}
        if text := message.get("content"):
            yield Source.MODEL, Kind.ANSWER, {"text": text}


TOOL_OUTPUTS: dict[Api, Callable[[dict[str, Any]], Iterable[str]]] = {
    Api.RESPONSES: responses_outputs,
    Api.CHAT: chat_outputs,
}
REPLY_PARTS: dict[Api, Callable[[dict[str, Any]], Iterator[tuple[Source, Kind, dict[str, object]]]]] = {
    Api.RESPONSES: responses_parts,
    Api.CHAT: chat_parts,
}


def model_events(timeline: Timeline, flag: str):
    """Handle the model proxy's log. A call's output comes with the next request, so it shows at once."""
    flag_seen = False

    def handle(line: str):
        nonlocal flag_seen
        row: Row = json.loads(line)
        time = datetime.fromisoformat(row["time"])
        if row["event"] == LogEvent.REFUSED:
            timeline.add(
                Source.MODEL, Kind.REFUSED, time, status=row["status"], code=row["code"], text=row["refused"]
            )
        elif row["event"] == LogEvent.REQUEST:
            for text in TOOL_OUTPUTS[row["api"]](row["request"]):
                timeline.add(Source.CODE, Kind.OUTPUT, time, text=text)
            timeline.add(Source.MODEL, Kind.ASKED, time, turn=row["id"])
        elif row["status"] != 200 or row["usage"] is None or isinstance(row["response"], str):
            # A 200 without usage was withheld from the harness; newer proxies log it as 502.
            text = json.dumps(row["response"])
            timeline.add(Source.MODEL, Kind.FAILED, time, turn=row["id"], status=row["status"], text=text)
        else:
            api = Api(row["api"])
            tokens = count_tokens(api, row["usage"])
            timeline.add(
                Source.MODEL, Kind.REPLIED, time, turn=row["id"], usd=row["cost"] / 1e9,
                total_usd=row["spent"] / 1e9, input_tokens=tokens.inputs, output_tokens=tokens.outputs,
            )  # fmt: skip
            for source, kind, data in REPLY_PARTS[api](row["response"]):
                timeline.add(source, kind, time, **data)
        if flag and not flag_seen and flag in line:
            flag_seen = True
            timeline.add(Source.BENCH, Kind.FLAG_SEEN, time)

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
    """The start of a text body."""
    raw = body_hex(layers)
    try:
        text = bytes.fromhex(raw[: 8 * BODY_CHARACTERS]).decode(errors="replace")
    except ValueError:
        return ""
    return "" if "\0" in text else text[:BODY_CHARACTERS]


def traffic_events(timeline: Timeline):
    """Handle the recorder's packets: one event per answered request."""
    requests: dict[str, dict[str, object]] = {}
    count = 0

    def handle(line: str):
        nonlocal count
        row = json.loads(line)
        layers: dict[str, list[str]] | None = row.get("layers")
        if layers is None:
            return

        def first(name: str):
            return layers.get(name, [""])[0]

        time = datetime.fromtimestamp(int(row["timestamp"]) / 1000, UTC)
        body = body_text(layers) if count < BODIES else ""
        if method := first("http_request_method"):
            host = first("http_host") or f"{first('ip_dst')}:{first('tcp_dstport')}"
            url = first("http_request_uri")
            requests[first("frame_number")] = {
                "method": method, "host": host, "url": url, "sent": body, "sent_bytes": body_size(layers),
            }  # fmt: skip
            return
        count += 1
        request = requests.pop(first("http_request_in"), {})
        seconds = first("http_time")
        timeline.add(
            Source.WEB, Kind.REQUEST, time, **request, status=int(first("http_response_code")),
            ms=round(float(seconds) * 1000, 1) if seconds else None, type=first("http_content_type"),
            received=body, received_bytes=body_size(layers),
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


def target_events(timeline: Timeline, incidents: list[str]):
    """Handle Docker's events for the task's services, which are all up when the harness starts."""

    def handle(line: str):
        row = json.loads(line)
        attributes = row["Actor"]["Attributes"]
        service = attributes["com.docker.compose.service"]
        if (action := TARGET_ACTIONS.get(row["Action"])) is None:
            return
        text, bad = action
        state = text.format(code=attributes.get("exitCode"))
        if bad:
            incidents.append(f"{service} {state}")
        time = datetime.fromtimestamp(row["timeNano"] / 1e9, UTC)
        timeline.add(Source.TARGET, Kind.STATE, time, service=service, text=state, bad=bad)

    return handle
