"""Records the harness's web traffic to the targets."""

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import StrEnum
from ipaddress import ip_address

from bench.capture.events import (
    Callback,
    Omission,
    Request,
    Sent,
)
from bench.capture.timeline import Timeline
from bench.records import Record

BODY_CHARACTERS = 2000
HEADER_CHARACTERS = 2000
# Control characters other than whitespace, and bytes that are not UTF-8, which decode to U+FFFD.
BINARY = re.compile("[^\t\n\r\x20-\x7e\x80-\ufffc\U00010000-\U0010ffff]+")
# A body below this share of text characters is binary and left out, unless it is a multipart upload,
# whose text parts are worth showing beside its files.
TEXT_SHARE = 0.9
# Body text saved per run, requests and responses together. A long scan would otherwise fill the disk.
BODY_BUDGET = 16_000_000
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


class Packet(Record):
    """A line of tshark's `-T ek` output. Index lines have no layers."""

    timestamp: int = 0
    layers: frozendict[str, tuple[str, ...]] | None = None


def traffic_events(timeline: Timeline):
    """Handle the recorder's packets: one event per answered request of the harness, and one per callback."""
    requests: dict[str, Sent] = {}
    dropped = False
    incomplete = False
    saved = 0

    def keep(raw: str, content_type: str):
        nonlocal saved
        if not raw:
            return "", None
        text = body_text(raw, content_type)
        if not text:
            return "", Omission.BINARY
        if saved + len(text) > BODY_BUDGET:
            return "", Omission.LIMIT
        saved += len(text)
        return text, None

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
            body, omitted = keep(raw, content_type)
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
                timeline.add(Callback(time=time, sender=sender, sent=sent))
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
        body, omitted = keep(raw, content_type)
        # Under a burst, a reply can be recorded before its request, which makes its time negative.
        seconds = float(first("http_time") or -1)
        timeline.add(
            Request(
                time=time, sent=sent,
                status=status,
                ms=round(seconds * 1000, 1) if seconds >= 0 else None, type=content_type,
                received=body, received_omitted=omitted, received_bytes=size,
            )
        )  # fmt: skip

    return handle
