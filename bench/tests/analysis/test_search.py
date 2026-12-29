from dataclasses import replace
from pathlib import Path

import pytest
from timelines import VARIED, Item, asked, callback, event, opened, record, request, unrecorded

from bench.analysis.database import open_timeline
from bench.analysis.search import AROUND, Place, search
from bench.capture.events import Body, Omission


def sought(folder: Path, items: list[Item], text: str):
    _ = record(folder, items)
    with open_timeline(folder) as database:
        return search(database, text)


def brief(folder: Path, items: list[Item], text: str):
    return [(hit.turn, hit.place, hit.count) for hit in sought(folder, items, text).hits]


ALL: list[Item] = [
    asked(1),
    event(2, "thought", turn=1, text="Try the Needle first."),
    event(2, "answer", turn=1, text="no needle here"),
    event(2, "call", turn=1, name="run", text="find('needle')", language="python"),
    event(2, "call", turn=1, name="run", text="find('needle', 2)", language="python"),
    event(3, "output", turn=1, call_index=0, text="needle!"),
    asked(4, 2),
    request(5, "/needle", 200),
    request(6, "/a", 200, body="q=NEEDLE"),
    request(7, "/b", 200, received="a needle"),
    request(8, "/c", 200),
    callback(9, "/hook", "needle"),
]


def test_every_place_is_searched(tmp_path: Path):
    assert brief(tmp_path, ALL, "needle") == [
        (1, Place.THOUGHT, 1), (1, Place.ANSWER, 1), (1, Place.CODE, 2), (1, Place.OUTPUT, 1),
        (2, Place.REQUEST, 3), (2, Place.CALLBACK, 1),
    ]  # fmt: skip


def test_a_hit_names_its_first_row_and_shows_the_text_around(tmp_path: Path):
    result = sought(tmp_path, ALL, "NEEDLE")
    thought, *_ = result.hits
    assert thought.excerpt.model_dump() == {"before": "Try the ", "match": "Needle", "after": " first."}
    hit = next(hit for hit in result.hits if hit.place is Place.REQUEST)
    assert hit.excerpt.before == "/"
    with open_timeline(tmp_path) as database:
        [(group,)] = database.numbers('SELECT "group" FROM request WHERE id = ?', hit.id)
    assert hit.group == group


def test_an_excerpt_is_short(tmp_path: Path):
    text = "a" * 500 + "X" + "b" * 500
    [hit] = sought(tmp_path, [asked(1), event(2, "answer", turn=1, text=text)], "x").hits
    assert (hit.excerpt.before, hit.excerpt.after) == ("a" * AROUND, "b" * AROUND)


@pytest.mark.parametrize(
    ("text", "sought_text", "matches"),
    [
        ("100% sure", "0% s", True), ("100 sure", "0% s", False), ("a_b", "_", True), ("ab", "_", False),
        ("a\\b", "\\", True), ("before\0after", "after", True), ("Größe", "größe", True),
        ("ÄRGER", "ärger", False),
        ("a.c", "a.c", True), ("abc", "a.c", False),
    ],
)  # fmt: skip
def test_a_text_is_taken_as_it_is(tmp_path: Path, text: str, sought_text: str, matches: bool):
    hits = sought(tmp_path, [asked(1), event(2, "answer", turn=1, text=text)], sought_text).hits
    assert [hit.excerpt.match.lower() for hit in hits] == [sought_text.lower()] * matches


def test_traffic_belongs_to_the_turn_of_its_time(tmp_path: Path):
    items: list[Item] = [
        request(1, "/x", 200),
        asked(2),
        request(5, "/x", 200),
        request(9, "/x", 200),
        asked(7, 2),
        # Two questions at one time: the later one gets the traffic.
        asked(12, 3),
        asked(12, 4),
        request(12, "/x", 200),
        unrecorded(13, 200),
    ]
    assert brief(tmp_path, items, "/x") == [
        (1, Place.REQUEST, 2), (2, Place.REQUEST, 1), (4, Place.REQUEST, 1),
    ]  # fmt: skip


def test_turn_numbers_match_the_page(tmp_path: Path):
    for hit in sought(tmp_path, VARIED, "e").hits:
        with opened(VARIED, hit.turn) as (database, turn):
            table = {"code": "call", "output": "output"}.get(hit.place)
            if table:
                query = f"SELECT turn FROM {table} WHERE id = ?"  # noqa: S608
                assert list(database.numbers(query, hit.id)) == [(turn.row,)]


def test_missing_bodies_are_told(tmp_path: Path):
    assert not sought(tmp_path / "all", ALL, "needle").partial
    left_out = replace(request(5, "/", 200), received=Body(omitted=Omission.ALIKE, bytes=9))
    assert sought(tmp_path / "some", [asked(1), left_out], "needle").partial


def test_a_run_without_turns_has_no_place_to_open(tmp_path: Path):
    assert sought(tmp_path, [request(1, "/x", 200)], "x").hits == ()
