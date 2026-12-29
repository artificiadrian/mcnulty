"""The SQLite timeline tells the same story as the earlier code, after every event and in any order."""

import random
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

import pytest
from old_timelines import to_old
from timelines import VARIED, Exchange, Item, Recording

from bench.analysis.database import open_timeline
from bench.analysis.timelines import Following, read_story
from bench.capture.events import Asked, TurnEvent
from bench.conversion import old_story
from bench.conversion.compare import describe_new, describe_old, differences
from bench.conversion.read import reduce


def shuffled(seed: int) -> list[Item]:
    """Sources deliver late and out of order, but a question always comes before what follows from it."""
    chance = random.Random(seed)  # noqa: S311
    delays = {id(item): chance.expovariate(1 / 3) if chance.random() < 0.4 else 0 for item in VARIED}
    items = sorted(VARIED, key=lambda item: (item.time.timestamp() + delays[id(item)], delays[id(item)]))
    questions = {item.turn: item for item in items if isinstance(item, Asked)}
    told: list[Item] = []
    for item in items:
        question = questions.pop(item.turn, None) if isinstance(item, TurnEvent) else None
        if question:
            told.append(question)
        if question is not item and not (isinstance(item, Asked) and question is None):
            told.append(item)
    # Equal times decide the order by arrival.
    return [
        replace(item, time=VARIED[6].time) if isinstance(item, Exchange) and chance.random() < 0.2 else item
        for item in told
    ]


def expected(items: Iterable[Item]):
    return describe_old(old_story.tell(reduce(to_old(item)) for item in items))


@pytest.mark.parametrize("seed", [None, *range(12)])
def test_every_event_tells_the_same_as_before(tmp_path: Path, seed: int | None):
    items = VARIED if seed is None else shuffled(seed)
    assert len(items) == len(VARIED)
    recording = Recording(tmp_path)
    following = Following(0)
    for count, item in enumerate(items, 1):
        _ = recording.put(item)
        with open_timeline(tmp_path) as database:
            story = following.advance(database).story
            assert story == read_story(tmp_path, live=True), count
            assert differences(expected(items[:count]), describe_new(database, story)) == (), count
