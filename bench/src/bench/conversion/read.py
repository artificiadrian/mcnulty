"""Reads an earlier timeline, `events.jsonl` or its packed form."""

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from pydantic import ValidationError

from bench.conversion.compare import fingerprint, old_exchange
from bench.conversion.old_events import EVENT, Call, Request, Seen, TimelineEvent
from bench.conversion.old_story import read_compaction


@dataclass(frozen=True, slots=True)
class Unreadable:
    """A line that holds no event."""

    number: int


def read_events(lines: Iterable[bytes]) -> Iterator[TimelineEvent | Unreadable]:
    for number, line in enumerate(lines, 1):
        try:
            event = EVENT.validate_json(line)
        except ValidationError:
            yield Unreadable(number)
        else:
            yield event


def find_compactions(lines: Iterable[bytes]):
    """The turns whose only call is a compaction, by the proxy's number. Early runs saved it as the text of an
    ordinary call, and whether it is the only one shows once the turn is over."""
    counts: Counter[int] = Counter()
    found: set[int] = set()
    for event in read_events(line for line in lines if b'"call"' in line):
        if isinstance(event, Call):
            counts[event.turn] += 1
            if read_compaction(event):
                found.add(event.turn)
    return frozenset(turn for turn in found if counts[turn] == 1)


def reduce(event: TimelineEvent) -> TimelineEvent | Seen:
    """Only the fingerprint of a request, which keeps a large run small in memory."""
    if isinstance(event, Request):
        return Seen(event.time, event.status, fingerprint(old_exchange(event)))
    return event
