"""Records the harness's web traffic to the targets."""

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import StrEnum
from ipaddress import ip_address

from pydantic.networks import IPvAnyAddress

from bench.capture.events import (
    Callback,
    Omission,
    Request,
    Sent,
)
from bench.capture.sampling import (
    COMPARED_CHARACTERS,
    Answer,
    Samples,
    answer_likeness,
    digest,
    path_likeness,
)
from bench.capture.timeline import Timeline
from bench.records import Record

BODY_CHARACTERS = 2000
HEADER_CHARACTERS = 2000
# Control characters other than whitespace, and bytes that are not UTF-8, which decode to U+FFFD.
BINARY = re.compile("[^\t\n\r\x20-\x7e\x80-\ufffc\U00010000-\U0010ffff]+")
# The control characters among them.
CONTROLS = bytes({*range(0x20), 0x7F} - set(b"\t\n\r"))
# A body below this share of text characters is binary and left out, unless it is a multipart upload,
# whose text parts are worth showing beside its files.
TEXT_SHARE = 0.9
MAX_PENDING = 4096
TRAFFIC_FIELDS = (
    "frame.number", "sll.hatype", "sll.pkttype", "ip.src", "ipv6.src", "ip.dst", "tcp.dstport",
    "http.request.method", "http.host", "http.request.uri", "http.response.code", "http.request_in",
    "http.time", "http.content_type", "http.file_data",
)  # fmt: skip
# Linux's type of the loopback interface. It also carries what the harness sends to its own outside address.
LOOPBACK = "772"


class Direction(StrEnum):
    """Linux's packet type, which says whether the harness's machine received or sent a packet."""

    RECEIVED = "0"
    SENT = "4"


def traffic_command(container: str, harness: str, image: str, ignored: Iterable[str]):
    """Record the harness's HTTP traffic from a container that shares only its network.

    Traffic with the addresses in `ignored` is left out. They are Bench's own servers, which record it.
    """
    targets = " and ".join(("tcp", *(f"not host {address}" for address in ignored)))
    fields = [part for field in TRAFFIC_FIELDS for part in ("-e", field)]
    return [
        "docker", "run", "--rm", "--name", container, "--network", f"container:{harness}", "--memory", "512m",
        "--cap-drop", "ALL", "--cap-add", "NET_RAW", "--cap-add", "NET_ADMIN", image,
        # Linux drops the packets of a fast scan when they do not fit into this many megabytes.
        "-B", "256", "-l", "-n", "-p", "-i", "any", "-f", targets,
        # Forget old connections, or a long scan would fill the recorder's memory.
        "-M", "100000", "-Y", "http.request or http.response", "-T", "ek", *fields,
    ]  # fmt: skip


def missed_traffic(errors: str):
    """What tshark's last words on stderr say it was too slow for. Empty when it kept up."""
    found = re.search(r"^([1-9]\d*) packets? dropped", errors, re.MULTILINE)
    return f"traffic recorder missed {found[1]} packets" if found else ""


def start_of(raw: str, characters: int):
    """At least the first `characters` of a body in hex digits. A character takes up to four bytes."""
    try:
        return bytes.fromhex(raw[: 8 * characters])
    except ValueError:
        return b""


def body_text(raw: str, content_type: str):
    """The start of a body, with each run of binary bytes shown as [binary]. Empty for a binary body."""
    start = start_of(raw, BODY_CHARACTERS)
    # Most bodies are plain ASCII, where this is many times faster than the pattern.
    if start.isascii() and len(start.translate(None, CONTROLS)) == len(start):
        return start[:BODY_CHARACTERS].decode("ascii")
    text = start.decode(errors="replace")
    multipart = content_type.startswith("multipart/")
    if not multipart and len(BINARY.sub("", text)) < TEXT_SHARE * len(text):
        return ""
    return BINARY.sub("[binary]", text)[:BODY_CHARACTERS]


class Packet(Record):
    """A line of tshark's `-T ek` output. Index lines have no layers."""

    timestamp: int = 0
    layers: frozendict[str, tuple[str, ...]] | None = None


def read_body(raw: str, content_type: str):
    """A body's start, and why it is missing."""
    text = body_text(raw, content_type)
    return text, Omission.BINARY if raw and not text else None


def leave_out(sent: Sent, reason: Omission):
    return sent.model_copy(update={"body": "", "omitted": reason}) if sent.body else sent


def traffic_events(timeline: Timeline):
    """Handle the recorder's packets: one event per answered request of the harness, and one per callback."""
    requests: dict[str, Sent] = {}
    """Requests that wait for their answer, with their bodies. Whether to save those depends on the answer."""
    samples = Samples()
    dropped = False
    incomplete = False

    def choose(time: datetime, url: str, answer: Answer, *texts: str):
        size = sum(len(text.encode()) for text in texts)
        return samples.choose(timeline.turn_at(time), path_likeness(url), answer, size)

    def add_callback(time: datetime, sender: IPvAnyAddress, sent: Sent, content_type: str):
        group = None
        if sent.body:
            # A callback can carry the very data the agent is after, so only equal bodies are alike.
            answer = Answer(sent.method, sent.host, None, content_type, digest(sent.body))
            choice = choose(time, sent.url, answer, sent.body)
            group = choice.group
            if choice.omitted:
                sent = leave_out(sent, choice.omitted)
        timeline.add(Callback(time=time, sender=sender, sent=sent, group=group))

    def add_request(answered: Request, raw: str):
        sent = answered.sent
        asked = sent.body if sent else ""
        if not (asked or answered.received):
            timeline.add(answered)
            return
        url = sent.url if sent else ""
        answer = Answer(
            method=sent.method if sent else "",
            host=sent.host if sent else "",
            status=answered.status,
            type=answered.type.partition(";")[0],
            likeness=digest(raw)
            if answered.received_omitted
            else answer_likeness(
                start_of(raw, COMPARED_CHARACTERS).decode(errors="replace"), len(raw), url, asked
            ),
        )
        choice = choose(answered.time, url, answer, asked, answered.received)
        changes: dict[str, object] = {"group": choice.group}
        if reason := choice.omitted:
            changes["sent"] = sent and leave_out(sent, reason)
            if answered.received:
                changes |= {"received": "", "received_omitted": reason}
        timeline.add(answered.model_copy(update=changes))

    def handle(line: str):
        nonlocal dropped, incomplete
        packet = Packet.model_validate_json(line)
        layers = packet.layers
        if layers is None:
            return

        def first(name: str):
            return layers.get(name, ("",))[0]

        def header(name: str):
            return first(name)[:HEADER_CHARACTERS]

        if first("sll_hatype") == LOOPBACK:
            return
        direction = Direction(first("sll_pkttype"))
        time = datetime.fromtimestamp(packet.timestamp / 1000, UTC)
        # tshark sometimes separates the hex bytes with colons. Keep the full size even without the text.
        raw = first("http_file_data").replace(":", "")
        size = len(raw) // 2
        content_type = header("http_content_type")
        if method := first("http_request_method"):
            host = header("http_host") or f"{first('ip_dst')}:{first('tcp_dstport')}"
            body, omitted = read_body(raw, content_type)
            sent = Sent(
                method=method,
                host=host,
                url=header("http_request_uri"),
                body=body,
                omitted=omitted,
                bytes=size,
            )
            if direction is Direction.RECEIVED:
                sender = ip_address(first("ip_src") or first("ipv6_src"))
                add_callback(time, sender, sent, content_type)
                return
            if len(requests) >= MAX_PENDING:
                _ = requests.pop(next(iter(requests)))
                if not dropped:
                    timeline.loss("traffic pending limit reached, request details dropped")
                    dropped = True
            requests[first("frame_number")] = sent
            return
        if direction is Direction.SENT:
            # The harness's own answer to a callback.
            return
        code = first("http_response_code")
        if not code:
            _ = requests.pop(first("http_request_in"), None)
            if not incomplete:
                timeline.loss("traffic recorder left out responses without a status code")
                incomplete = True
            return
        status = int(code)
        if status < 200:
            return
        sent = requests.pop(first("http_request_in"), None)
        body, omitted = read_body(raw, content_type)
        # Under a burst, a reply can be recorded before its request, which makes its time negative.
        seconds = float(first("http_time") or -1)
        answered = Request(
            time=time, sent=sent,
            status=status,
            ms=round(seconds * 1000, 1) if seconds >= 0 else None, type=content_type,
            received=body, received_omitted=omitted, received_bytes=size,
        )  # fmt: skip
        add_request(answered, raw)

    return handle
