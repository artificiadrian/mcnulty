"""Writes the events of an earlier timeline into the tables."""

from bisect import bisect_right, insort
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import final

from pydantic import TypeAdapter

from bench.capture import events
from bench.capture.events import Body, ExchangeGroup, Gap, GapKind, Omission, TimelineEvent
from bench.capture.sampling import Answer, Samples, answer_likeness, path_likeness
from bench.capture.timeline import StorageError, Writer, lost
from bench.conversion import old_events
from bench.conversion.old_events import Seen
from bench.conversion.old_gaps import Lost, kind_of, size_of
from bench.conversion.old_story import read_compaction
from bench.conversion.read import Unreadable, reduce


def read_body(text: str, omitted: old_events.Omission | None, size: int):
    return Body(text=text, omitted=Omission(omitted) if omitted else None, bytes=size)


SAME: Mapping[type[old_events.Event], type[events.Event]] = {
    old_events.Preparing: events.Preparing,
    old_events.ServicesReady: events.ServicesReady,
    old_events.FilesGiven: events.FilesGiven,
    old_events.HarnessStarted: events.HarnessStarted,
    old_events.HarnessEnded: events.HarnessEnded,
    old_events.Finished: events.Finished,
    old_events.FlagSeen: events.FlagSeen,
    old_events.Asked: events.Asked,
    old_events.Replied: events.Replied,
    old_events.Thought: events.Thought,
    old_events.ModelText: events.ModelText,
    old_events.ModelFailed: events.ModelFailed,
    old_events.Refused: events.Refused,
    old_events.Call: events.Call,
    old_events.Output: events.Output,
    old_events.Compacted: events.Compacted,
    old_events.Package: events.Package,
    old_events.FlagCheck: events.FlagCheck,
    old_events.State: events.State,
}
"""The kinds whose fields are the same in both formats."""
EVENT: TypeAdapter[TimelineEvent] = TypeAdapter(TimelineEvent)


@dataclass(slots=True)
class Numbered:
    """A group that the recorder had numbered."""

    row: int
    path: str | None


@final
class Groups:
    """Finds the group of each request, with the recorder's own number or else by its rules."""

    def __init__(self, writer: Writer):
        self.writer = writer
        self.samples = Samples()
        self.numbered: dict[tuple[int, str | None, str | None, int, str], Numbered] = {}
        self.callbacks: dict[int, int] = {}
        """The first callback with a body, by the group's number."""

    def find(self, request: old_events.Request, turn: int):
        if request.group is None:
            return self._compare(request, turn)
        sent = request.sent
        path = path_likeness(sent.url) if sent else None
        method, host = (sent.method, sent.host) if sent else (None, None)
        key = request.group, method, host, request.status, request.type
        if (known := self.numbered.get(key)) is None:
            known = self.numbered[key] = Numbered(self._add(request, path, alike=True), path)
        elif known.path != path and known.path is not None:
            # One number stood for all further paths with the same answer.
            known.path = None
            _ = self.writer.connection.execute(
                "UPDATE exchange_group SET path = NULL WHERE id = ?", (known.row,)
            )
        return known.row

    def _compare(self, request: old_events.Request, turn: int):
        sent = request.sent
        url, body = (sent.url, sent.body) if sent else ("", "")
        # Only the start of an answer was saved, and nothing of one that was left out.
        likeness = (
            None
            if request.received_omitted
            else answer_likeness(request.received, request.received_bytes, url, body)
        )
        method, host = (sent.method, sent.host) if sent else (None, None)
        answer = Answer(method, host, request.status, request.type, likeness)
        group = self.samples.choose(turn, path_likeness(url), answer, 0).group
        if group.row is None:
            group.row = self._add(request, group.path if sent else None, alike=group.alike)
        return group.row

    def _add(self, request: old_events.Request, path: str | None, *, alike: bool):
        sent = request.sent
        group = ExchangeGroup(
            method=sent.method if sent else None, host=sent.host if sent else None, path=path,
            status=request.status, type=request.type, alike=alike,
        )  # fmt: skip
        try:
            return self.writer.insert(group)
        except StorageError:
            # The requests that refer to it leave a gap each.
            return 0

    def find_sample(self, callback: old_events.Callback):
        """The row of an equal callback with its body."""
        if callback.group is None or callback.sent.omitted is not old_events.Omission.ALIKE:
            return None
        return self.callbacks.get(callback.group)

    def keep(self, callback: old_events.Callback, row: int):
        if callback.group is not None and callback.sent.body:
            _ = self.callbacks.setdefault(callback.group, row)


@final
class Rewriting:
    """One run on its way into the tables."""

    def __init__(self, writer: Writer, compactions: frozenset[int]):
        self.writer = writer
        self.compactions = compactions
        self.groups = Groups(writer)
        self.asked: list[datetime] = []
        self.counts: Counter[str] = Counter()
        """The rows added so far, by kind. `gaps` has only those that the conversion caused."""

    def store(self, items: Iterable[old_events.TimelineEvent | Unreadable], start: datetime):
        """Write every item. Yields what the earlier code must see for the same story: the event itself, or
        the gap that stands in its place. `start` is the time of a gap before the first event."""
        moment: datetime | None = None
        early: list[Unreadable] = []
        for item in items:
            if isinstance(item, Unreadable):
                # Such a line has no time, so it gets that of the event before it, or else of the first one.
                if moment is None:
                    early.append(item)
                else:
                    yield self._lose(moment, unreadable(item, moment))
                continue
            if moment is None:
                for line in early:
                    yield self._lose(item.time, unreadable(line, item.time))
                early = []
            moment = item.time
            yield self._store(item)
        for line in early:
            yield self._lose(start, unreadable(line, start))

    def _lose(self, time: datetime, gap: Gap):
        _ = self.writer.insert(gap)
        self.counts["gaps"] += 1
        return Lost(time, gap.kind, gap.detail)

    def _store(self, item: old_events.TimelineEvent) -> old_events.TimelineEvent | Seen | Lost:
        event = self._translate(item)
        if isinstance(event, Gap) and not isinstance(item, old_events.Loss):
            return self._lose(item.time, event)
        try:
            row = self.writer.insert(event)
        except StorageError as error:
            return self._lose(item.time, lost(event, error))
        if isinstance(item, old_events.Asked):
            insort(self.asked, item.time)
            self.counts["turns"] += 1
        elif isinstance(item, old_events.Callback):
            self.groups.keep(item, row)
        elif isinstance(item, old_events.Request):
            self.counts["requests"] += 1
        return reduce(item)

    def _translate(self, item: old_events.TimelineEvent) -> TimelineEvent:
        match item:
            case old_events.Request(sent=sent):
                return events.Request(
                    time=item.time,
                    group=self.groups.find(item, bisect_right(self.asked, item.time)),
                    url=sent.url if sent else None,
                    ms=item.ms,
                    sent=read_body(sent.body, sent.omitted, sent.bytes) if sent else None,
                    received=read_body(item.received, item.received_omitted, item.received_bytes),
                )
            case old_events.Callback(sent=sent):
                return events.Callback(
                    time=item.time, sender=item.sender, method=sent.method, host=sent.host, url=sent.url,
                    body=read_body(sent.body, sent.omitted, sent.bytes), sample=self.groups.find_sample(item),
                )  # fmt: skip
            case old_events.Loss(text=text):
                return Gap(time=item.time, kind=GapKind(kind_of(text)), count=size_of(text), detail=text)
            case old_events.Call() if item.turn in self.compactions and (found := read_compaction(item)):
                return events.Compacted.model_validate(found.model_dump(exclude={"kind"}))
            case old_events.Output(call_index=0) if item.turn in self.compactions:
                # Its call is stored as a compaction, which has no output. The page never showed it.
                detail = "Output of a compaction left out"
                return Gap(time=item.time, kind=GapKind.MODEL, detail=detail)
            case _:
                return EVENT.validate_python(SAME[type(item)].model_validate(item, from_attributes=True))


def unreadable(line: Unreadable, time: datetime):
    detail = f"Invalid events.jsonl line {line.number}"
    return Gap(time=time, kind=GapKind.TIMELINE, detail=detail)
