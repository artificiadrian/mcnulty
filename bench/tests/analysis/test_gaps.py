import pytest
from timelines import BATCH as NAME
from timelines import (
    EVENTS,
    OLDER,
    asked,
    event,
    finished,
    found,
    harness_ended,
    lost,
    replied,
    request,
    rerecord,
    result,
    tell,
)

from bench.analysis.digest import digest
from bench.analysis.gaps import Problem
from bench.dashboard.library import Library
from bench.saved.batches import save_summary
from bench.verdicts import Status

LINE = "traffic recorder line {} unreadable (ValidationError: timestamp int_parsing)"


def test_equal_gaps_of_a_turn_share_a_line():
    texts = [LINE.format(number) for number in range(26)]
    story = tell(
        [
            lost(0.5, "target events follower could not start"),
            asked(1),
            *(lost(2, text) for text in texts),
            lost(2.5, "traffic recorder line 99 copy failed"),
            replied(3),
            asked(5, 2),
            lost(4, "traffic recorder line 100 unreadable (ValueError)"),
            harness_ended(9, 0),
            lost(9.5, "traffic recorder missed 120 packets"),
            event(10, "finished", status=Status.PASS, text=""),
        ]
    )
    first, second = story.turns
    assert [(line.kind, line.count) for line in first.facts.gaps] == [("services", 1), ("requests", 28)]
    assert first.facts.gaps[1].samples == (
        texts[0],
        "traffic recorder line 99 copy failed",
        "traffic recorder line 100 unreadable (ValueError)",
    )
    assert second.facts.gaps == ()
    assert [(line.kind, line.count) for line in story.gaps] == [("packets", 120)]
    assert digest(story).gaps == 149


def test_gaps_without_a_turn_stay_with_the_run():
    story = tell([event(0, "preparing"), lost(1, LINE.format(1))])
    assert [line.count for line in story.gaps] == [1]


@pytest.mark.parametrize(
    ("text", "counted"),
    [
        (LINE.format(1), True),
        ("traffic recorder missed 120 packets", True),
        ("traffic recorder follower exited early", True),
        ("model.jsonl line 3 unreadable (ValueError)", False),
        ("something else", False),
    ],
)
def test_only_lost_web_traffic_keeps_the_turns_known(library: Library, text: str, *, counted: bool):
    folder = library.root / NAME
    save_summary(folder, [result("xbow/a", Status.PASS, usd=1)])
    _ = rerecord(folder / "xbow/a/1", [*EVENTS, finished(Status.PASS), lost(8, text)])
    batch = found(library.batch(NAME, OLDER))
    assert ("xbow" in batch.turns) is counted
    assert (found(batch.comparison).turns is not None) is counted
    facts = found(batch.runs[0].facts)
    assert (facts.complete, facts.gaps > 0) == (counted, True)


def test_a_whole_timeline_in_doubt_is_no_gap_of_a_turn():
    story = tell([asked(1), request(2, "/", 200)], live=False)
    assert (story.problem, story.complete, story.all_gaps) == (Problem.INCOMPLETE, False, [])
