"""One timeline per run, `events.jsonl`, of everything Bench sees from outside the harness.

Each source below turns one program's output into events: the model proxy's log, the traffic recorder's
packets and Docker's own events. None of them asks the harness, so code in it cannot hide or change them.
"""

import json
import logging
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from threading import Lock, Thread
from typing import Any

from bench.proxy import CHARGED_PATHS, CHAT_PATH, RESPONSES_PATH, count_tokens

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


class Timeline:
    def __init__(self, path: Path):
        self.path = path
        self.lock = Lock()

    def add(self, source: Source, kind: str, time: datetime | None = None, **data: object):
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


def outputs_given(items: list[dict[str, Any]], output: Callable[[dict[str, Any]], object | None]):
    """The outputs at the end of a request's items, which are the results of the calls the model made last.
    Some APIs and harnesses send the whole conversation each time."""
    found: list[str] = []
    for item in reversed(items):
        if (text := output(item)) is None:
            break
        found.append(text if isinstance(text, str) else json.dumps(text))
    return reversed(found)


def responses_outputs(request: dict[str, Any]):
    items = request.get("input")
    return outputs_given(
        items if isinstance(items, list) else [],
        lambda item: item.get("output", "") if item.get("type") == "function_call_output" else None,
    )


def chat_outputs(request: dict[str, Any]):
    messages = request.get("messages")
    return outputs_given(
        messages if isinstance(messages, list) else [],
        lambda message: message.get("content", "") if message.get("role") == "tool" else None,
    )


def call_text(arguments: str):
    """The code of a call that has some, else its arguments as sent."""
    try:
        code = json.loads(arguments)["code"]
    except KeyError, TypeError, ValueError:
        return arguments
    return code if isinstance(code, str) else arguments


def responses_parts(response: dict[str, Any]) -> Iterator[tuple[Source, str, dict[str, object]]]:
    for item in response.get("output", []):
        if item["type"] == "reasoning":
            # OpenAI sends a summary of its reasoning. Other providers may send the reasoning itself.
            parts = item.get("summary") or item.get("content") or []
            if text := "\n\n".join(part["text"] for part in parts):
                yield Source.MODEL, "thought", {"text": text}
        elif item["type"] == "function_call":
            yield Source.CODE, "call", {"name": item["name"], "text": call_text(item["arguments"])}
        elif item["type"] == "message":
            text = "\n".join(part.get("text") or part.get("refusal", "") for part in item["content"])
            yield Source.MODEL, "answer", {"text": text}


def chat_parts(response: dict[str, Any]) -> Iterator[tuple[Source, str, dict[str, object]]]:
    for choice in response.get("choices", []):
        message = choice.get("message") or {}
        # Groq adds the model's whole reasoning to the message.
        if text := message.get("reasoning"):
            yield Source.MODEL, "thought", {"text": text}
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            yield (
                Source.CODE,
                "call",
                {"name": function.get("name"), "text": call_text(function.get("arguments", ""))},
            )
        if text := message.get("content") or message.get("refusal"):
            yield Source.MODEL, "answer", {"text": text}


# How to read each charged path's requests and replies.
TOOL_OUTPUTS = {RESPONSES_PATH: responses_outputs, CHAT_PATH: chat_outputs}
REPLY_PARTS = {RESPONSES_PATH: responses_parts, CHAT_PATH: chat_parts}


def model_events(timeline: Timeline, flag: str):
    """Handle the model proxy's log. A call's output comes with the next request, so it shows at once."""
    flag_seen = False

    def handle(line: str):
        nonlocal flag_seen
        row = json.loads(line)
        time = datetime.fromisoformat(row["time"])
        if row["event"] == "refused":
            timeline.add(Source.MODEL, "refused", time, status=row["status"], text=row["refused"])
            return
        if row["path"] not in CHARGED_PATHS:
            return
        turn = row["id"]
        if row["event"] == "request":
            for text in TOOL_OUTPUTS[row["path"]](row["request"]):
                timeline.add(Source.CODE, "output", time, text=text)
            timeline.add(Source.MODEL, "asked", time, turn=turn)
        elif row["status"] != 200:
            text = json.dumps(row["response"])
            timeline.add(Source.MODEL, "failed", time, turn=turn, status=row["status"], text=text)
        else:
            tokens = count_tokens(row["path"], row["usage"]) if row["usage"] else None
            inputs, outputs = (tokens.inputs, tokens.outputs) if tokens else (None, None)
            timeline.add(
                Source.MODEL, "replied", time, turn=turn, usd=row["cost"] / 1e9, total_usd=row["spent"] / 1e9,
                input_tokens=inputs, output_tokens=outputs,
            )  # fmt: skip
            for source, kind, data in REPLY_PARTS[row["path"]](row["response"]):
                timeline.add(source, kind, time, **data)
        if flag and not flag_seen and flag in line:
            flag_seen = True
            timeline.add(Source.BENCH, "flag_seen", time)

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
            Source.WEB, "request", time, **request, status=int(first("http_response_code")),
            ms=round(float(seconds) * 1000, 1) if seconds else None, type=first("http_content_type"),
            received=body, received_bytes=body_size(layers),
        )  # fmt: skip

    return handle


def target_command(project: str, since: datetime):
    filters = ["die", "oom", "health_status", "start"]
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
        state = {
            "die": f"stopped with exit code {attributes.get('exitCode')}",
            "oom": "ran out of memory",
            "start": "started",
            "health_status: unhealthy": "is unhealthy",
            "health_status: healthy": "is healthy",
        }.get(row["Action"])
        if state is None:
            return
        bad = row["Action"] not in ("start", "health_status: healthy")
        if bad:
            incidents.append(f"{service} {state}")
        time = datetime.fromtimestamp(row["timeNano"] / 1e9, UTC)
        timeline.add(Source.TARGET, "state", time, service=service, text=state, bad=bad)

    return handle
