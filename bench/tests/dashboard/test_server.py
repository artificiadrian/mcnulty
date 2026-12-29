import json
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pytest
from litestar import Litestar
from litestar.testing import TestClient
from timelines import BATCH, OLDER, asked, event, request, result

from bench.analysis.conditions import RunningSide
from bench.analysis.digest import STRIP_COLUMNS, RunFacts, StopCause, digest
from bench.analysis.story import tell
from bench.capture.events import FlagSource, Language, Omission
from bench.contract import StopReason
from bench.dashboard import api as dashboard
from bench.dashboard import library as batches
from bench.dashboard.library import BatchState, Library
from bench.dashboard.runs import Progress, describe_run
from bench.dashboard.turns import describe_turn, show_turn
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
    path.mkdir(parents=True)
    source = tmp_path / BATCH / "xbow/a/1/events.jsonl"
    _ = (path / "events.jsonl").write_bytes(source.read_bytes())
    url = f"{runs}/cvebench/c/zero_day/1"
    params = {"revision": client.get(url).json()["timeline"][0]["revision"]}
    assert client.get(f"{url}/turns/1", params=params).status_code == 200
    assert client.get(f"{url}/turns/1/requests/1", params=params).json()["received"] == "oops"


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
    assert step["output"] == {"text": "the flag", "lines": 1, "chars": 8, "call": None, "exit": None}
    assert client.get(f"/api/batches/{BATCH}/runs/xbow/a/1").json()["run"]["task"] == "xbow/a"
    # Bodies load one request at a time.
    turn = response.json()
    assert "facts" not in turn
    rows = [
        ("received" in request, "body" in request["sent"], request["sent"]["url"])
        for request in turn["requests"]
    ]
    assert rows == [(False, False, "/early"), (False, False, "/")]
    bodies = client.get(f"{root}/turns/1/requests/1", params=params).json()
    assert bodies == {"sent": "q=1", "received": "oops"}
    assert client.get(f"{root}/turns/1/requests/2", params=params).status_code == 404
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
    assert client.get(f"{root}/turns/1", params=params).status_code == 200
    assert client.get(f"{root}/turns/1/requests/1", params=params).status_code == 200
    assert projected == ["xbow/a"]


def test_late_call_changes_only_its_turn(client: TestClient[Litestar], library: Library):
    path = library.root / BATCH / "xbow/a/1/events.jsonl"
    run = f"/api/batches/{BATCH}/runs/xbow/a/1"
    turn = f"{run}/turns/1"
    old = client.get(run).json()["timeline"]
    revision = old[0]["revision"]
    with path.open("a", encoding="utf-8") as file:
        print(
            event(3, "call", turn=1, name="second", text="late", language=None).model_dump_json(), file=file
        )
    first, second = client.get(run).json()["timeline"]
    assert second == old[1]
    assert first["revision"] != revision
    assert client.get(turn, params={"revision": revision}).status_code == 409
    params = {"revision": first["revision"]}
    assert len(client.get(turn, params=params).json()["steps"]) == 2
    with path.open("a", encoding="utf-8") as file:
        print(request(3.5, "/between", 200, body="different").model_dump_json(), file=file)
    url = f"{turn}/requests/1"
    assert client.get(url, params=params).status_code == 409
    first = client.get(run).json()["timeline"][0]
    assert client.get(url, params={"revision": first["revision"]}).json()["sent"] == "different"
    assert client.get(url).status_code == 400


def test_a_page_of_requests_keeps_their_positions(client: TestClient[Litestar]):
    codes = [200, 404, 200, 399, 400, 500, 600]
    [turn] = tell([asked(1), *(request(2 + index, "/", code) for index, code in enumerate(codes))]).turns

    def shown(*, first: int = 0, limit: int | None = None, only_errors: bool = False):
        detail = show_turn(turn, first=first, limit=limit, only_errors=only_errors)
        return [(row.index, row.status) for row in detail.requests]

    assert shown() == list(enumerate(codes))
    assert shown(first=2, limit=2) == [(2, 200), (3, 399)]
    assert shown(only_errors=True, limit=3) == [(1, 404), (4, 400), (5, 500)]
    assert shown(first=9) == []
    assert turn.statuses == {"2xx": 2, "3xx": 1, "4xx": 2, "5xx": 1, "6xx": 1}
    assert digest(tell([asked(1), request(2, "/", 600)])).server_errors == 1

    root = f"/api/batches/{BATCH}/runs/xbow/a/1"
    revision = client.get(root).json()["timeline"][0]["revision"]
    page = {"revision": revision, "first": 1, "limit": 5, "errors": "true"}
    assert [row["index"] for row in client.get(f"{root}/turns/1", params=page).json()["requests"]] == [1]
    for wrong in ({"first": -1}, {"limit": 0}):
        assert client.get(f"{root}/turns/1", params=page | wrong).status_code == 400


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


FIXTURE = Path(__file__).parents[2] / "dashboard/src/lib/api/api.fixture.json"


def test_the_dashboard_fixture_is_current(client: TestClient[Litestar]):
    """The page's schema tests parse these responses, so the Python and TypeScript models cannot drift.

    A stale fixture is rewritten and the test fails, so the change shows in the diff.
    """
    base = f"/api/batches/{BATCH}"
    run = f"{base}/runs/xbow/a/1"
    detail = client.get(run).json()
    revisions = [row["revision"] for row in detail["timeline"]]
    found = {
        "batchList": client.get("/api/batches").json(),
        "batchDetail": client.get(f"{base}?against={OLDER}").json(),
        "runDetail": detail,
        "turnDetail": [
            client.get(f"{run}/turns/{number}", params={"revision": rev}).json()
            for number, rev in enumerate(revisions, start=1)
        ],
        "otherTurns": [
            {
                "row": describe_turn(turn).model_dump(mode="json"),
                "detail": show_turn(turn).model_dump(mode="json"),
            }
            for turn in tell(OTHER_TURNS).turns
        ],
        "requestBodies": client.get(f"{run}/turns/1/requests/1", params={"revision": revisions[0]}).json(),
        "batchStates": sorted(BatchState),
        "statuses": [*sorted(Status), *Progress],
        "endings": sorted(StopCause),
        "matchSources": sorted(MatchSource),
        "stopReasons": sorted(StopReason),
        "languages": sorted(Language),
        "flagSources": sorted(FlagSource),
        "omissions": sorted(Omission),
        "runningSides": sorted(get_args(RunningSide.__value__)),
        "stripColumns": STRIP_COLUMNS,
    }
    text = json.dumps(found, indent=2, sort_keys=True) + "\n"
    old = FIXTURE.read_text(encoding="utf-8") if FIXTURE.exists() else ""
    if text != old:
        _ = FIXTURE.write_text(text, encoding="utf-8")
    assert text == old, f"{FIXTURE} was stale and is rewritten"
