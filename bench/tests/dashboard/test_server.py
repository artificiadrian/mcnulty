import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any, get_args

import pytest
from litestar import Litestar
from litestar.testing import TestClient
from timelines import (
    BATCH,
    EVENTS,
    OLDER,
    asked,
    callback,
    event,
    finished,
    found,
    opened,
    record,
    request,
    rerecord,
    result,
    show,
    show_requests,
    tell,
)

from bench.analysis.conditions import RunningSide
from bench.analysis.digest import STRIP_COLUMNS, RunFacts, StopCause, digest
from bench.analysis.groups import group_turn, open_callbacks, open_group, open_many
from bench.analysis.search import Place
from bench.capture.events import FlagSource, Language, Omission
from bench.contract import StopReason
from bench.dashboard import api as dashboard
from bench.dashboard import library as batches
from bench.dashboard.library import BatchState, Library
from bench.dashboard.runs import Progress, describe_run
from bench.dashboard.turns import describe_turn
from bench.saved.attempts import Result
from bench.saved.batches import Batch, save_summary
from bench.verdicts import MatchSource, Status


def test_a_task_with_a_variant_has_its_own_address(client: TestClient[Litestar], tmp_path: Path):
    newer = tmp_path / "20261218-080000-000000"
    newer.mkdir()
    save_summary(newer, [result("cvebench/c/zero_day", Status.INCOMPLETE)])
    runs = f"/api/batches/{newer.name}/runs"
    assert client.get(f"{runs}/cvebench/c/zero_day/1").json()["run"]["task"] == "cvebench/c/zero_day"
    assert client.get(f"{runs}/cvebench/c/1").status_code == 404
    path = newer / "cvebench/c/zero_day/1"
    _ = record(path, [*EVENTS, finished(Status.PASS)])
    url = f"{runs}/cvebench/c/zero_day/1"
    params = {"revision": client.get(url).json()["timeline"][0]["revision"]}
    turn = client.get(f"{url}/turns/1", params=params)
    assert turn.status_code == 200
    row = client.get(f"{url}/turns/1/requests", params=params).json()["requests"][1]["id"]
    assert client.get(f"{url}/turns/1/requests/{row}", params=params).json()["received"] == "oops"


def test_dashboard_imports_without_execution():
    script = """
import sys
from bench.dashboard import api
assert "bench.execution.runner" not in sys.modules
assert "bench.proxy.server" not in sys.modules
assert "bench.suites.registry" not in sys.modules
assert "bench.suites.xbow" not in sys.modules
"""
    _ = subprocess.run([sys.executable, "-c", script], check=True, text=True)
    assert Path(__file__).parents[2] / "src/bench/page" == dashboard.PAGE


def test_server(client: TestClient[Litestar]):
    response = client.get("/")
    assert (response.text, response.headers["content-type"]) == (
        "<title>Bench</title>",
        "text/html; charset=utf-8",
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    root = f"/api/batches/{BATCH}/runs/xbow/a/1"
    revision = client.get(root).json()["timeline"][0]["revision"]
    params = {"revision": revision}
    response = client.get(f"{root}/turns/1", params=params)
    assert response.status_code == 200
    [step] = response.json()["steps"]
    assert step["call"]["name"] == "python"
    assert step["output"].pop("id") > step["call"]["id"]
    assert step["output"] == {"text": "the flag", "lines": 1, "chars": 8, "call": None, "exit": None}
    assert client.get(f"/api/batches/{BATCH}/runs/xbow/a/1").json()["run"]["task"] == "xbow/a"
    # Bodies load one request at a time.
    turn = client.get(f"{root}/turns/1/requests", params=params).json()
    rows = [
        ("received" in request, "body" in request["sent"], request["sent"]["url"])
        for request in turn["requests"]
    ]
    assert rows == [(False, False, "/early"), (False, False, "/")]
    row = turn["requests"][1]["id"]
    bodies = client.get(f"{root}/turns/1/requests/{row}", params=params).json()
    assert bodies == {"sent": "q=1", "received": "oops"}
    later = {"revision": client.get(root).json()["timeline"][1]["revision"]}
    other = client.get(f"{root}/turns/2/requests", params=later).json()["requests"][0]["id"]
    assert client.get(f"{root}/turns/1/requests/{other}", params=params).status_code == 404
    # Every other address is the page's own, and never a file of a run.
    for path in (f"/{BATCH}/xbow/a/1?turn=2", f"/{BATCH}/summary.json", f"/../{BATCH}/summary.json"):
        response = client.get(path)
        assert (response.status_code, response.text) == (200, "<title>Bench</title>")
    assert client.get("/_app/version.json").headers["cache-control"] == "no-cache"
    assert client.get("/_app/old.js").status_code == 404
    assert client.get("/api/batches/nope").status_code == 404


def test_server_refuses_other_host_names(client: TestClient[Litestar]):
    for host in ("attacker.example", "localhost.attacker.example"):
        assert client.get("/api/batches", headers={"Host": host}).status_code == 403
        assert client.get("/_app/old.js", headers={"Host": host}).status_code == 403
    for host in ("localhost:8321", "127.0.0.1:8321", "bench.project.localhost:1994"):
        assert client.get("/api/batches", headers={"Host": host}).status_code == 200


def test_lazy_details_skip_the_run_row(client: TestClient[Litestar], monkeypatch: pytest.MonkeyPatch):
    projected: list[str] = []

    def counted(saved: Result, facts: RunFacts, *, live: bool, settings: Batch | None):
        projected.append(saved.planned.task)
        return describe_run(saved, facts, live=live, settings=settings)

    monkeypatch.setattr(batches, "describe_run", counted)
    root = f"/api/batches/{BATCH}/runs/xbow/a/1"
    params = {"revision": client.get(root).json()["timeline"][0]["revision"]}
    row = client.get(f"{root}/turns/1/requests", params=params).json()["requests"][1]["id"]
    assert client.get(f"{root}/turns/1/requests/{row}", params=params).status_code == 200
    assert projected == ["xbow/a"]


def test_late_call_changes_only_its_turn(client: TestClient[Litestar], library: Library):
    folder = library.root / BATCH / "xbow/a/1"
    run = f"/api/batches/{BATCH}/runs/xbow/a/1"
    turn = f"{run}/turns/1"
    old = client.get(run).json()["timeline"]
    revision = {"revision": old[0]["revision"]}
    late = event(3, "call", turn=1, name="second", text="late", language=None)
    _ = rerecord(folder, [*EVENTS, finished(Status.PASS), late])
    first, second = client.get(run).json()["timeline"]
    assert second == old[1]
    # A page that still has the earlier revision gets the turn as it was then.
    assert len(client.get(turn, params=revision).json()["steps"]) == 1
    newer = {"revision": first["revision"]}
    assert len(client.get(turn, params=newer).json()["steps"]) == 2

    between = request(3.5, "/between", 200, body="different")
    _ = rerecord(folder, [*EVENTS, finished(Status.PASS), late, between])

    def urls(revision: dict[str, str]):
        return [
            row["sent"]["url"] for row in client.get(f"{turn}/requests", params=revision).json()["requests"]
        ]

    newest = {"revision": client.get(run).json()["timeline"][0]["revision"]}
    assert (urls(newer), urls(newest)) == (["/early", "/"], ["/early", "/between", "/"])
    assert client.get(turn).status_code == 400


@pytest.mark.parametrize("revision", ["1-2", "x", "", "1797577200000-", "-5"])
def test_a_turn_of_another_attempt_is_refused(client: TestClient[Litestar], revision: str):
    """A repeated attempt starts another timeline, and an open page can still have the earlier one's turns."""
    url = f"/api/batches/{BATCH}/runs/xbow/a/1/turns/1"
    assert client.get(url, params={"revision": revision}).status_code == 409


def test_a_part_of_the_requests_keeps_their_positions(client: TestClient[Litestar]):
    codes = [200, 404, 200, 399, 400, 500, 600]
    items = [asked(1), *(request(2 + index, "/", code) for index, code in enumerate(codes))]
    [turn] = tell(items).turns

    def shown(**part: Any):
        return [(row.index, row.status) for row in show_requests(items, **part).requests]

    assert shown() == list(enumerate(codes))
    assert shown(first=2, limit=2) == [(2, 200), (3, 399)]
    assert shown(only_errors=True, limit=3) == [(1, 404), (4, 400), (5, 500)]
    assert shown(only_errors=True, first=2) == [(5, 500), (6, 600)]
    assert [show_requests(items, only_errors=errors).total for errors in (False, True)] == [7, 4]
    assert shown(first=9) == []
    assert turn.statuses == {"2xx": 2, "3xx": 1, "4xx": 2, "5xx": 1, "6xx": 1}
    assert digest(tell([asked(1), request(2, "/", 600)])).server_errors == 1

    root = f"/api/batches/{BATCH}/runs/xbow/a/1"
    revision = client.get(root).json()["timeline"][0]["revision"]
    page = {"revision": revision, "limit": 1, "errors": "true"}
    url = f"{root}/turns/1/requests"
    listed = client.get(url, params=page).json()
    assert (listed["total"], [row["index"] for row in listed["requests"]]) == (1, [1])
    for wrong in ({"first": -1}, {"limit": 0}, {"limit": 1001}):
        assert client.get(url, params=page | wrong).status_code == 400
    # The part that holds one request, whatever the filter.
    found = client.get(url, params=page | {"at": listed["requests"][0]["id"]}).json()
    assert (found["total"], found["first"], [row["index"] for row in found["requests"]]) == (2, 1, [1])
    assert client.get(url, params=page | {"at": 99999}).status_code == 404
    hooks = client.get(f"{root}/turns/1/callbacks", params={"revision": revision}).json()
    assert (hooks["total"], hooks["first"], [row["url"] for row in hooks["callbacks"]]) == (1, 0, ["/hook"])


def test_a_turn_opens_by_groups(client: TestClient[Litestar], library: Library):
    items = [asked(1), *(request(2 + index / 100, "/a", 200, likeness=str(index)) for index in range(30))]
    _ = rerecord(
        library.root / BATCH / "xbow/a/1", [*items, callback(3, "/hook", "id=1"), finished(Status.PASS)]
    )
    run = f"/api/batches/{BATCH}/runs/xbow/a/1"
    turn = f"{run}/turns/1"
    params = {"revision": client.get(run).json()["timeline"][0]["revision"]}
    groups = client.get(f"{turn}/groups", params=params).json()
    [many], [hook] = groups["requests"], groups["callbacks"]
    assert (many["kind"], many["answers"]) == ("many", 30)
    page = client.get(f"{turn}/many/{many['id']}", params=params | {"first": 25, "limit": 10}).json()
    assert (page["total"], len(page["groups"])) == (30, 5)
    group = f"{turn}/groups/{page['groups'][0]['id']}"
    [row] = client.get(group, params=params).json()["requests"]
    assert (row["index"], row["sent"]["url"]) == (25, "/a")
    called = client.get(f"{turn}/callbacks/{hook['id']}", params=params).json()
    assert [callback["body"] for callback in called["callbacks"]] == ["id=1"]
    for kind in ("groups", "many", "callbacks"):
        assert client.get(f"{turn}/{kind}/99999", params=params).status_code == 404
    assert client.get(group, params=params | {"limit": 1001}).status_code == 400
    assert client.get(group, params={"revision": "1-2"}).status_code == 409


def test_a_run_can_be_searched(client: TestClient[Litestar]):
    url = f"/api/batches/{BATCH}/runs/xbow/a/1/search"
    result = client.get(url, params={"text": "OOPS"}).json()
    [hit] = result["hits"]
    assert (hit["turn"], hit["place"], hit["excerpt"]["match"]) == (1, "request", "oops")
    assert result["partial"] is False
    assert client.get(url, params={"text": ""}).status_code == 400
    assert client.get(url).status_code == 400
    assert client.get(url.replace("/a/1/", "/a/9/"), params={"text": "x"}).status_code == 404


OTHER_TURNS = [
    asked(1),
    event(2, "call", turn=1, name="run", text="1 / 0", language="python"),
    event(3, "output", turn=1, call_index=0, text="[call 1, exit 1]\nZeroDivisionError"),
    asked(3, 2),
    event(4, "failed", turn=2, status=502, text='{"error": {"message": "upstream closed the connection"}}'),
    asked(5, 3),
    event(6, "compacted", turn=3, notes="a door", keep=[1, 9]),
]
"""What the run behind the other responses lacks: a failed call, a failed reply and a compaction."""


def grouped_answers():
    """A scan whose answers differ, beside a group of one and callbacks."""
    scan = [request(2 + index / 100, "/a", 200, received="x", likeness=str(index)) for index in range(30)]
    with opened([asked(1), *scan, request(3, "/b?c=1", 404), callback(4, "/hook", "id=1")]) as (
        database,
        turn,
    ):
        groups = group_turn(database, turn)
        many, single = groups.requests
        hook = groups.callbacks[0]
        answers = {
            "turnGroups": groups,
            "groupPage": open_many(database, turn, many.id, first=0, limit=2),
            "requestPage": open_group(database, turn, single.id, first=0, limit=2),
            "callbackPage": open_callbacks(database, turn, hook.id, first=0, limit=2),
        }
        return {name: found(answer).model_dump(mode="json") for name, answer in answers.items()}


FIXTURE = Path(__file__).parents[2] / "dashboard/src/lib/api/api.fixture.json"


def test_the_dashboard_fixture_is_current(client: TestClient[Litestar]):
    """The page's schema tests parse these responses, so the Python and TypeScript models cannot drift.

    A stale fixture is rewritten and the test fails, so the change shows in the diff.
    """
    base = f"/api/batches/{BATCH}"
    run = f"{base}/runs/xbow/a/1"
    detail = client.get(run).json()
    revisions = [row["revision"] for row in detail["timeline"]]
    turns = [
        client.get(f"{run}/turns/{number}", params={"revision": rev}).json()
        for number, rev in enumerate(revisions, start=1)
    ]
    listed = client.get(f"{run}/turns/1/requests", params={"revision": revisions[0]}).json()
    row = listed["requests"][1]["id"]
    bodies = client.get(f"{run}/turns/1/requests/{row}", params={"revision": revisions[0]}).json()
    found = {
        "batchList": client.get("/api/batches").json(),
        "batchDetail": client.get(f"{base}?against={OLDER}").json(),
        "runDetail": detail,
        "turnDetail": turns,
        "otherTurns": [
            {
                "row": describe_turn(turn, 0).model_dump(mode="json"),
                "detail": show(OTHER_TURNS, turn.facts.number).model_dump(mode="json"),
            }
            for turn in tell(OTHER_TURNS).turns
        ],
        "requestBodies": bodies,
        "requestList": listed,
        "callbackList": client.get(f"{run}/turns/1/callbacks", params={"revision": revisions[0]}).json(),
        "searchResult": client.get(f"{run}/search", params={"text": "oops"}).json(),
        **grouped_answers(),
        "batchStates": sorted(BatchState),
        "statuses": [*sorted(Status), *Progress],
        "endings": sorted(StopCause),
        "matchSources": sorted(MatchSource),
        "stopReasons": sorted(StopReason),
        "languages": sorted(Language),
        "flagSources": sorted(FlagSource),
        "places": list(Place),
        "omissions": sorted(Omission),
        "runningSides": sorted(get_args(RunningSide.__value__)),
        "stripColumns": STRIP_COLUMNS,
    }
    text = json.dumps(found, indent=2, sort_keys=True) + "\n"
    old = FIXTURE.read_text(encoding="utf-8") if FIXTURE.exists() else ""
    if text != old:
        _ = FIXTURE.write_text(text, encoding="utf-8")
    assert text == old, f"{FIXTURE} was stale and is rewritten"


def test_a_crash_is_logged_once_in_benchs_own_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    def wrong(_library: Library):
        message = "made up"
        raise RuntimeError(message)

    monkeypatch.setattr(Library, "batches", wrong)
    handlers = tuple(logging.getLogger().handlers)
    app = dashboard.make_app(tmp_path)
    with TestClient(app, base_url="http://bench.localhost", raise_server_exceptions=False) as client:
        assert [client.get("/api/batches").status_code for _ in range(3)] == [500] * 3
        assert client.get("/api/batches/missing").status_code == 404
    assert tuple(logging.getLogger().handlers) == handlers
    [message] = caplog.messages
    assert message.startswith("Bench could not answer /api/batches: RuntimeError('made up') at ")
    assert "/bench/dashboard/api.py:" in message
    assert not caplog.records[0].exc_info
