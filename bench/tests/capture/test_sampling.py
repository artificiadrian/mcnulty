"""Which bodies of a run's web traffic are saved."""

import json
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import final

import pytest

from bench.analysis.timelines import read_story
from bench.capture import sampling
from bench.capture.events import EVENT, Asked, Callback, FlagSeen, Omission, Request
from bench.capture.model_events import ModelStream
from bench.capture.sampling import SAME_ANSWER_PATHS, SAMPLES, answer_likeness, outline, path_likeness
from bench.capture.timeline import Timeline
from bench.capture.traffic import traffic_events
from bench.dashboard.turns import show_turn
from bench.proxy.records import LogEvent, ProxyPath, RefusalCode, RefusedRow

START = datetime.fromisoformat("2026-12-29T10:00:00+00:00")
WRONG = '{"ok":false,"error":"wrong password"}'


@final
class Recorder:
    """A recorder that gets whole exchanges, `second` seconds after the start."""

    def __init__(self, folder: Path):
        self.timeline = Timeline(folder / "events.jsonl")
        self.handle: Callable[[str], None] = traffic_events(self.timeline)
        self.frame = 0

    def begin_turn(self, turn: int, second: float):
        event = Asked(time=START + timedelta(seconds=second), turn=turn)
        self.timeline.begin_turn(event.time)
        self.timeline.add(event)

    def packet(self, second: float, **layers: str):
        self.frame += 1
        time = str(int((START.timestamp() + second) * 1000))
        layers = {"sll_hatype": "1", "frame_number": str(self.frame)} | layers
        self.handle(
            json.dumps({"timestamp": time, "layers": {name: [value] for name, value in layers.items()}})
        )
        return str(self.frame)

    def exchange(
        self,
        second: float,
        url: str,
        received: str,
        *,
        body: str = "",
        status: int = 200,
        method: str = "POST",
    ):
        frame = self.packet(
            second,
            sll_pkttype="4",
            http_request_method=method,
            http_host="app",
            http_request_uri=url,
            http_file_data=body.encode().hex(),
        )
        _ = self.packet(
            second,
            sll_pkttype="0",
            http_request_in=frame,
            http_response_code=str(status),
            http_content_type="application/json",
            http_file_data=received.encode().hex(),
        )

    def callback(self, second: float, body: str):
        _ = self.packet(
            second,
            sll_pkttype="0",
            http_request_method="POST",
            http_host="agent",
            http_request_uri="/hook",
            ip_src="10.0.0.2",
            http_file_data=body.encode().hex(),
        )

    def events(self):
        return [EVENT.validate_json(line) for line in self.timeline.path.read_text("utf-8").splitlines()]

    def requests(self):
        return [event for event in self.events() if isinstance(event, Request)]


@pytest.fixture
def recorder(tmp_path: Path):
    return Recorder(tmp_path)


def saved(requests: Iterable[Request]):
    """The requests with their bodies, after checking that none lost only one of the two."""
    rows = list(requests)
    for row in rows:
        assert row.sent
        assert row.sent.omitted == (row.received_omitted if row.sent.bytes else None)
        assert bool(row.received) is (row.received_omitted is None)
    return [row for row in rows if row.received]


def test_one_success_among_equal_failures_is_kept(recorder: Recorder):
    for index in range(20_001):
        found = index == 10_000
        received = '{"ok":true}' if found else WRONG
        recorder.exchange(index / 5000, "/login", received, body=f"password=guess{index}", status=200)
    rows = recorder.requests()
    assert len(rows) == 20_001
    kept = saved(rows)
    assert [rows.index(row) for row in kept] == [0, 1, 2, 3, 4, 10_000]
    assert kept[-1].sent
    assert (kept[-1].sent.body, kept[-1].received) == ("password=guess10000", '{"ok":true}')
    # A row without its bodies still says all that it said before.
    left_out = rows[-1]
    assert left_out.sent
    assert (left_out.sent.url, left_out.status, left_out.received_bytes) == ("/login", 200, len(WRONG))
    assert (left_out.sent.bytes, left_out.received_omitted) == (len("password=guess20000"), Omission.ALIKE)


def test_ids_tokens_and_echoed_input_do_not_make_an_answer_different(recorder: Recorder):
    for index in range(10, 400):
        word = "".join(chr(ord("a") + int(digit)) for digit in f"{index:04}")
        name = f'{word}\' OR "x"="{word}'
        received = json.dumps(
            {
                "error": f"no user {name}",
                "id": index,
                "trace": f"9aF{index}xQ7bLm2pRt5vWz",
                "at": f"2026-12-29T10:18:{index % 60:02}.{index}Z",
                "took": index / 7,
            }
        )
        recorder.exchange(1, f"/user/{index}", received, body=json.dumps({"name": name}))
    rows = recorder.requests()
    assert len(saved(rows)) == SAMPLES
    assert len({row.group for row in rows}) == 1


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"status": 500}, 2),
        ({"received": '{"ok":1}'}, 2),
        ({"received": WRONG + " "}, 2),
        ({"url": "/admin"}, 2),
        ({"method": "PUT"}, 2),
        ({"body": "other=1"}, 1),
        ({"url": "/login?next=9"}, 1),
    ],
)
def test_what_makes_an_exchange_different(recorder: Recorder, change: dict[str, object], expected: int):
    usual: dict[str, object] = {
        "url": "/login",
        "received": WRONG,
        "body": "a=1",
        "status": 200,
        "method": "POST",
    }
    for row in [*[usual] * SAMPLES, usual | change]:
        recorder.exchange(1, **row)  # pyright: ignore[reportArgumentType]
    assert len({row.group for row in recorder.requests()}) == expected


def test_a_scan_for_pages_is_one_group_after_its_first_paths(recorder: Recorder):
    for index in range(300):
        name = "".join(chr(ord("a") + int(digit)) for digit in f"{index:03}")
        recorder.exchange(1, f"/{name}", f"Cannot GET /{name}", status=404)
    recorder.exchange(1, "/zzz", "Welcome", status=200)
    kept = saved(recorder.requests())
    assert len(kept) == SAME_ANSWER_PATHS + SAMPLES + 1
    assert kept[-1].received == "Welcome"


def test_a_turn_of_different_answers_leaves_the_next_turn_its_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(sampling, "RUN_BYTES", 100_000)
    monkeypatch.setattr(sampling, "LEAST_PER_TURN", 3000)
    recorder = Recorder(tmp_path)
    letters = str.maketrans("0123456789", "abcdefghij")
    for turn in range(1, 41):
        recorder.begin_turn(turn, turn * 10)
        for index in range(60):
            text = f"{index} {turn}".translate(letters) * 60
            recorder.exchange(turn * 10 + 1, "/search", text)
        recorder.exchange(turn * 10 + 2, "/normal", '{"page":"small"}', body="q=1")
    turns = read_story(recorder.timeline.path.parent).turns
    sizes = [sum(len(row.received) for row in saved(turn.requests)) for turn in turns]
    assert 9000 < sizes[0] <= 10_000
    assert all(2500 < size <= 10_000 for size in sizes)
    assert sum(sizes) < 100_000 + 40 * 3000
    reasons = Counter(row.received_omitted for turn in turns for row in turn.requests)
    assert reasons[Omission.TURN_LIMIT]
    assert reasons.keys() <= {None, Omission.TURN_LIMIT}
    # The normal turn after them keeps everything.
    recorder.begin_turn(41, 500)
    recorder.exchange(501, "/normal", '{"page":"small"}', body="q=1")
    [last] = read_story(recorder.timeline.path.parent).turns[-1].requests
    assert last.sent
    assert (last.sent.body, last.received) == ("q=1", '{"page":"small"}')


def test_another_status_is_saved_after_the_turns_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sampling, "RUN_BYTES", 0)
    monkeypatch.setattr(sampling, "LEAST_PER_TURN", 1000)
    recorder = Recorder(tmp_path)
    recorder.begin_turn(1, 0)
    words = [f"{index:03}".translate(str.maketrans("0123456789", "abcdefghij")) * 50 for index in range(60)]
    for word in words:
        recorder.exchange(1, "/search", word, status=404)
    for word in words[: SAMPLES + 1]:
        recorder.exchange(1, "/search", word, status=200)
    [turn] = read_story(recorder.timeline.path.parent).turns
    assert turn.requests[59].received_omitted is Omission.TURN_LIMIT
    assert [bool(row.received) for row in turn.requests[60:]] == [True] * SAMPLES + [False]


def test_each_turn_gets_its_own_samples(recorder: Recorder):
    for turn in (1, 2):
        recorder.begin_turn(turn, turn * 10)
        for index in range(20):
            recorder.exchange(turn * 10 + 1, "/login", WRONG, body=f"pin={index}")
    first, second = read_story(recorder.timeline.path.parent).turns
    for turn in (first, second):
        assert len(saved(turn.requests)) == SAMPLES
        rows = show_turn(turn).requests
        assert [row.sample for row in rows] == [None] * SAMPLES + [0] * (20 - SAMPLES)


def test_traffic_that_is_handled_late_still_belongs_to_its_turn(recorder: Recorder):
    recorder.begin_turn(1, 0)
    recorder.begin_turn(2, 10)
    for second in [*[5] * 10, *[11] * 10]:
        recorder.exchange(second, "/login", WRONG)
    for turn in read_story(recorder.timeline.path.parent).turns:
        assert len(saved(turn.requests)) == SAMPLES


def test_the_number_of_groups_is_bounded(recorder: Recorder, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sampling, "MAX_GROUPS", 3)
    monkeypatch.setattr(sampling, "MAX_KINDS", 0)
    for word in ("a", "b", "c", "d", "a"):
        recorder.exchange(1, "/", word)
    assert [row.received_omitted for row in recorder.requests()] == [
        None,
        None,
        None,
        Omission.TURN_LIMIT,
        None,
    ]


def test_only_equal_callbacks_are_alike(recorder: Recorder):
    recorder.begin_turn(1, 0)
    for body in [*["ping=10"] * 7, "pin=1234", "pin=5678"]:
        recorder.callback(1, body)
    rows = [event for event in recorder.events() if isinstance(event, Callback)]
    assert [row.sent.omitted for row in rows] == [None] * 5 + [Omission.ALIKE] * 2 + [None] * 2
    [turn] = read_story(recorder.timeline.path.parent).turns
    assert [row.sample for row in show_turn(turn).callbacks] == [None] * 5 + [0] * 2 + [None] * 2


def test_the_flag_is_found_while_bodies_are_left_out(recorder: Recorder):
    flag = "FLAG{fixture}"
    for _ in range(SAMPLES + 1):
        recorder.exchange(1, "/", flag)
    assert recorder.requests()[-1].received_omitted is Omission.ALIKE
    model = ModelStream(recorder.timeline, flag)
    refused = RefusedRow(
        time=START,
        event=LogEvent.REFUSED,
        path=ProxyPath("/openai/v1/responses"),
        model=None,
        status=400,
        code=RefusalCode.PROXY,
        refused=flag,
        spent=0,
    )
    model(refused.model_dump_json())
    assert isinstance(recorder.events()[-1], FlagSeen)


def test_outline_keeps_words_and_lone_digits():
    assert outline('{"ok":1,"id":42,"at":"2026-12-29"}') == '{"ok":1,"id":#,"at":"#"}'
    assert outline("3f2a1b4c-aaaa-bbbb-cccc-0123456789ab 1.5 Login-Page-007") == "# # Login-Page-#"
    assert (
        outline("aB3dE5fG7-I9jK1lM3nO5pQ7== InvalidCredentialsException") == "# InvalidCredentialsException"
    )
    assert path_likeness("/user/1?x=2") == path_likeness("/user/9999") != path_likeness("/users/1")


def test_a_difference_after_the_saved_start_counts():
    page = "<p>same</p>" * 1000
    assert len({answer_likeness(page + end, 0, "/", "") for end in ("denied", "welcome")}) == 2
    # Beyond the compared part, only the size can tell.
    long = "<p>same</p>" * 10_000
    assert len({answer_likeness(long, size, "/", "") for size in (1, 2)}) == 2


def test_hostile_text_is_compared_in_linear_time():
    # A pattern that backtracks would take minutes here.
    for unit in ("a", "1", "a-", "aB-", "1a", "1.", "a_1-"):
        text = unit * (64_000 // len(unit))
        assert len(outline(text)) <= len(text)
