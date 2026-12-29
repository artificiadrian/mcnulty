from collections.abc import Callable
from dataclasses import replace
from ipaddress import ip_address
from itertools import count
from pathlib import Path

from timelines import Exchange, Item, Recording, asked, callback, found, moment, opened, request, unrecorded

from bench.analysis.database import open_timeline
from bench.analysis.exchanges import read_bodies
from bench.analysis.groups import (
    MANY,
    ManyAnswers,
    RequestGroup,
    group_turn,
    open_callbacks,
    open_group,
    open_many,
)
from bench.analysis.opened import open_turn
from bench.capture.events import Body, Omission


def grouped(items: list[Item], number: int = 1):
    with opened(items, number) as (database, turn):
        return group_turn(database, turn)


def scan(amount: int, url: Callable[[int], str] = lambda _: "/search", status: int = 200):
    """Requests whose answers all differ."""
    return [
        request(2 + index / 1000, url(index), status, received=f"answer {index}", likeness=str(index))
        for index in range(amount)
    ]


def test_similar_requests_share_a_row_and_the_odd_one_stands_out():
    items: list[Item] = [
        asked(1),
        *(request(2 + index, f"/item/{index}", 200, received="x" * index) for index in range(8)),
    ]
    items.insert(4, request(4.5, "/item/99", 500, received="oops"))
    usual, odd = grouped(items).requests
    assert isinstance(usual, RequestGroup)
    assert isinstance(odd, RequestGroup)
    assert (usual.method, usual.host, usual.path, usual.status) == ("GET", "web:80", "/item/#", 200)
    assert (usual.count, usual.first, usual.ms) == (8, moment(2), 1.0)
    assert (usual.received.smallest, usual.received.largest) == (0, 7)
    # The first one's body was empty, so there was nothing to save.
    assert len(usual.samples) == 5
    assert (odd.status, odd.count, odd.alike) == (500, 1, True)


def test_groups_follow_their_first_request_and_not_their_arrival():
    items: list[Item] = [
        asked(1),
        request(5, "/late", 200),
        request(3, "/early", 200),
        request(6, "/early", 200),
    ]
    assert [row.path for row in grouped(items).requests] == ["/early", "/late"]


def test_a_group_counts_only_what_lies_in_the_turn():
    """A request can arrive before the question that starts its turn, and joins a group of the turn before."""
    early = [asked(1), request(2, "/", 200), request(5, "/", 200)]
    items: list[Item] = [*early, asked(4, 2), request(6, "/", 200)]
    counts = [[row.count for row in grouped(items, number).requests] for number in (1, 2)]
    assert counts == [[1], [1, 1]]


def test_a_group_opens_to_its_samples_and_then_pages():
    items: list[Item] = [asked(1), request(1.5, "/", 404)]
    left_out = Body(omitted=Omission.ALIKE, bytes=5)
    items += [request(2 + index, f"/{index}0", 200, received="body") for index in range(5)]
    items += [
        *(replace_received(request(10 + index, f"/{index}0", 200), left_out) for index in range(20)),
    ]
    with opened(items) as (database, turn):
        other, group = group_turn(database, turn).requests
        assert isinstance(group, RequestGroup)
        page = found(open_group(database, turn, group.id, first=20, limit=10))
        assert page.total == group.count == 25
        assert tuple(row.id for row in page.samples) == group.samples
        assert [row.index for row in page.samples] == [1, 2, 3, 4, 5]
        assert [row.index for row in page.requests] == [21, 22, 23, 24, 25]
        assert {row.sample for row in page.requests} == {1}
        assert found(read_bodies(database, turn, group.samples[0])).received == "body"
        assert found(open_group(database, turn, group.id, first=99, limit=10)).requests == ()
        assert found(open_group(database, turn, other.id, first=0, limit=10)).total == 1
        assert open_group(database, turn, 999, first=0, limit=10) is None


def replace_received(item: Exchange, body: Body):

    return replace(item, received=body)


def test_very_different_answers_share_a_row_that_opens_to_its_groups():
    alike = [request(1.5 + index / 100, "/search", 200, likeness="usual") for index in range(6)]
    items: list[Item] = [asked(1), *alike, *scan(MANY + 1), request(9, "/search", 500)]
    with opened(items) as (database, turn):
        usual, many, error = group_turn(database, turn).requests
        assert isinstance(usual, RequestGroup)
        assert usual.count == 6
        assert isinstance(error, RequestGroup)
        assert isinstance(many, ManyAnswers)
        assert (many.method, many.path, many.status) == ("GET", "/search", 200)
        assert (many.answers, many.count, many.compared) == (MANY + 1, MANY + 1, True)
        assert many.first == moment(2)
        page = found(open_many(database, turn, many.id, first=MANY, limit=5))
        assert (page.total, len(page.groups)) == (MANY + 1, 1)
        inside = found(open_many(database, turn, many.id, first=0, limit=5)).groups
        assert [group.count for group in inside] == [1] * 5
        assert found(open_group(database, turn, inside[3].id, first=0, limit=5)).total == 1
        assert open_many(database, turn, usual.id, first=0, limit=5) is None


def test_a_few_different_answers_keep_their_rows():
    assert len(grouped([asked(1), *scan(MANY)]).requests) == MANY


def test_many_paths_with_different_answers_share_a_row():
    letters = [f"/{first}{second}" for first in "abcdef" for second in "ghijkl"]
    [row] = grouped([asked(1), *scan(len(letters), lambda index: letters[index])]).requests
    assert isinstance(row, ManyAnswers)
    assert (row.path, row.answers) == (None, len(letters))


def test_answers_that_were_not_compared_make_the_number_a_lower_bound():
    more = [request(5 + index / 100, "/search", 200, received="?", alike=False) for index in range(30)]
    [row] = grouped([asked(1), *scan(MANY), *more]).requests
    assert isinstance(row, ManyAnswers)
    assert (row.answers, row.count, row.compared) == (MANY, MANY + 30, False)


def test_a_group_of_one_names_the_whole_path():
    items: list[Item] = [
        asked(1), request(2, "/item/7?a=1", 200), request(3, "/item/8", 404), request(4, "/item/9", 404),
        callback(5, "/hook/7"), callback(6, "/loop/7"), callback(7, "/loop/8"),
    ]  # fmt: skip
    groups = grouped(items)
    rows = [(row.path, row.url) for row in groups.requests if isinstance(row, RequestGroup)]
    assert rows == [("/item/#", "/item/7?a=1"), ("/item/#", None)]
    assert [(row.path, row.url) for row in groups.callbacks] == [("/hook/#", "/hook/7"), ("/loop/#", None)]


def test_a_request_without_its_start_has_a_row():
    [row] = grouped([asked(1), unrecorded(2, 302), unrecorded(3, 302)]).requests
    assert isinstance(row, RequestGroup)
    assert (row.method, row.host, row.path, row.count, row.ms) == (None, None, None, 2, None)


def test_the_usual_response_time_ignores_a_slow_request():

    items = [replace(request(2 + index, "/", 200), ms=ms) for index, ms in enumerate((3.0, 5.0, 900.0))]
    [row] = grouped([asked(1), *items]).requests
    assert row.ms == 5.0


def test_callbacks_group_by_sender_method_path_and_equal_body():

    seconds = count(2)

    def called(url: str, body: str = "", **changes: object):
        return callback(next(seconds), url, body).model_copy(update=changes)

    items: list[Item] = [
        asked(1),
        called("/steal?c=1", "id=1"),
        called("/steal?c=2", "id=1"),
        called("/steal", "id=2"),
        called("/other", "id=1"),
        called("/steal", "id=1", sender=ip_address("10.0.0.3")),
        called("/steal", "id=1", method="PUT"),
    ]
    with opened(items) as (database, turn):
        rows = group_turn(database, turn).callbacks
        assert [(row.path, row.body, row.count) for row in rows] == [
            ("/steal", "id=1", 2), ("/steal", "id=2", 1), ("/other", "id=1", 1), ("/steal", "id=1", 1),
            ("/steal", "id=1", 1),
        ]  # fmt: skip
        page = found(open_callbacks(database, turn, rows[0].id, first=1, limit=5))
        assert (page.total, [row.url for row in page.callbacks]) == (2, ["/steal?c=2"])
        assert open_callbacks(database, turn, 999, first=0, limit=5) is None


def test_left_out_callbacks_join_the_one_that_kept_its_body(tmp_path: Path):
    recording = Recording(tmp_path)
    kept = recording.put(asked(1), callback(2, "/hook", "found"))
    left_out = {"body": Body(omitted=Omission.ALIKE, bytes=5), "sample": kept}
    last = recording.put(*(callback(3 + index, "/hook").model_copy(update=left_out) for index in range(3)))
    with open_timeline(tmp_path) as database:
        [row] = group_turn(database, found(open_turn(database, 1, last))).callbacks
    assert (row.id, row.count, row.body, row.omitted) == (kept, 4, "found", None)
