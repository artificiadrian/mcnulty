"""Writes made-up events in the earlier format, for the tests that compare the two."""

from collections.abc import Iterable
from pathlib import Path

from timelines import Exchange, Item

from bench.capture import events
from bench.conversion import old_events


def to_old(item: Item) -> old_events.TimelineEvent:
    match item:
        case Exchange():
            sent, received = item.sent, item.received
            return old_events.Request(
                time=item.time,
                sent=old_events.Sent(
                    method=item.method, host=item.host, url=item.url, body=sent.text, omitted=omitted(sent),
                    bytes=sent.bytes,
                )
                if sent and item.method is not None and item.host is not None and item.url is not None
                else None,
                status=item.status, ms=item.ms, type=item.type, received=received.text,
                received_omitted=omitted(received), received_bytes=received.bytes,
            )  # fmt: skip
        case events.Callback():
            return old_events.Callback(
                time=item.time, sender=item.sender,
                sent=old_events.Sent(
                    method=item.method, host=item.host, url=item.url, body=item.body.text,
                    omitted=omitted(item.body), bytes=item.body.bytes,
                ),
            )  # fmt: skip
        case events.Gap():
            return old_events.Loss(time=item.time, text=item.detail)
        case _:
            kinds = {
                "ModelText": old_events.Kind.ANSWER,
                "ModelFailed": old_events.Kind.FAILED,
                "FlagSeen": old_events.Kind.FLAG_SEEN,
            }
            name = type(item).__name__
            kind = kinds.get(name) or "".join(f"_{c.lower()}" if c.isupper() else c for c in name)[1:]
            return old_events.EVENT.validate_python({"kind": kind, **item.model_dump(exclude={"kind"})})


def omitted(body: events.Body):
    return old_events.Omission(body.omitted) if body.omitted else None


def old_lines(items: Iterable[Item]):
    return b"".join(to_old(item).model_dump_json().encode() + b"\n" for item in items)


def write_old(folder: Path, items: Iterable[Item]):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "events.jsonl"
    _ = path.write_bytes(old_lines(items))
    return path
