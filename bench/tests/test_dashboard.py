import inspect
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_type_hints

import pytest
from litestar import Litestar
from litestar.testing import TestClient

from bench import cli, dashboard
from bench.report import SHOWN_CHARS, Ending, Library, SavedResult, clip, digest, tell
from bench.results import Result, batch_lock, save_summary
from bench.runner import Harness, exclusive
from bench.suite import Status, Task
from bench.timeline import Kind

BATCH = "20261218-070000-000000"
OLDER = "20261218-060000-000000"
START = datetime(2026, 12, 18, 7, tzinfo=UTC)


def event(second: float, source: str, kind: str, **data: object) -> dict[str, object]:
    time = (START + timedelta(seconds=second)).isoformat(timespec="milliseconds")
    return {"time": time, "source": source, "kind": kind, **data}


def replied(second: float):
    return event(second, "model", "replied", usd=0.5, input_tokens=10, output_tokens=None)


EVENTS = [
    event(0, "bench", "preparing"),
    event(1, "web", "request", url="/early", status=200),
    event(2, "model", "asked"),
    replied(3),
    event(3, "code", "call", name="python", text="print(1)"),
    event(4, "web", "request", url="/", status=500, sent="q=1", received="oops"),
    event(4.5, "target", "state", service="web", text="is unhealthy", bad=True),
    event(5, "code", "output", text="the flag"),
    event(5, "model", "asked"),
    event(5, "bench", "flag_seen"),
    replied(6),
    event(6, "model", "answer", text="done"),
    event(7, "bench", "harness_ended", exit_code=0),
]


def result(task: str, status: Status, attempt: int = 1):
    return Result(task, attempt, status, None, None, "", 7, 0)


@pytest.fixture
def library(tmp_path: Path):
    for name, status in ((OLDER, Status.FAIL), (BATCH, Status.PASS)):
        run_dir = tmp_path / name / "xbow/a/1"
        run_dir.mkdir(parents=True)
        # A running batch may have written only a part of the last line.
        lines = [*map(json.dumps, EVENTS), '{"time": "2026']
        (run_dir / "events.jsonl").write_text("\n".join(lines), encoding="utf-8")
        save_summary(tmp_path / name, [result("xbow/a", status), result("xbow/b", Status.INCOMPLETE)])
    return Library(tmp_path)


def test_events_become_turns():
    story = tell(EVENTS)
    first, second = story.turns
    assert [request["url"] for request in first.requests] == ["/early", "/"]
    assert (first.calls, first.outputs) == ([{"name": "python", "text": "print(1)"}], ["the flag"])
    assert first.ended == second.asked
    assert (second.answer, second.ended) == ("done", story.harness_ended)
    assert story.incidents[0]["turn"] == 1


def test_the_page_gets_the_start_of_a_long_output_and_its_size():
    long = "line\n" * SHOWN_CHARS
    assert clip(long) == {"text": long[:SHOWN_CHARS], "lines": SHOWN_CHARS + 1, "chars": len(long)}
    assert clip("a\nb") == {"text": "a\nb", "lines": 2, "chars": 3}


def test_a_flag_in_a_question_came_from_the_turn_before():
    assert tell(EVENTS).answer_turn == 1
    seen_in_reply = [item for item in EVENTS if item["kind"] != "flag_seen"]
    seen_in_reply.insert(-1, event(6, "bench", "flag_seen"))
    assert tell(seen_in_reply).answer_turn == 2


def ended(exit_code: int | None, *events: dict[str, object]):
    return digest(
        tell([event(0, "model", "asked"), *events, event(9, "bench", "harness_ended", exit_code=exit_code)])
    )


def test_a_run_names_its_ending():
    reply = event(2, "model", "answer", text="done")
    call = event(2, "code", "call", name="python", text="print(1)")
    spent = event(3, "model", "refused", status=429, text="the budget is spent")
    failed = event(2, "model", "failed", status=503, text="{}")
    assert ended(0, replied(1), reply)["ending"] is Ending.REPLY
    assert ended(0, replied(1), call)["ending"] is Ending.STOPPED
    assert ended(None, replied(1), call)["ending"] is Ending.TIME
    assert ended(0, replied(1), call, spent)["ending"] is Ending.BUDGET
    assert ended(1, failed)["ending"] is Ending.MODEL
    assert ended(2, replied(1), call)["ending"] is Ending.HARNESS
    assert ended(130, replied(1), call)["ending"] is None
    assert digest(tell(EVENTS[:-1]))["ending"] is None


def test_endings_read_the_declared_fields():
    """Newer events say whether Bench's timeout stopped the harness and why the proxy refused."""
    call = event(2, "code", "call", name="python", text="print(1)")
    timed_out = event(9, "bench", "harness_ended", exit_code=None, timed_out=True)
    never_started = event(9, "bench", "harness_ended", exit_code=None, timed_out=False)
    other_429 = event(3, "model", "refused", status=429, code="bench_proxy", text="slow down")
    spent = event(3, "model", "refused", status=429, code="insufficient_quota", text="spent")
    assert digest(tell([event(0, "model", "asked"), replied(1), call, timed_out]))["ending"] is Ending.TIME
    assert (
        digest(tell([event(0, "model", "asked"), replied(1), call, never_started]))["ending"]
        is not Ending.TIME
    )
    assert ended(0, replied(1), call, other_429)["ending"] is Ending.STOPPED
    assert ended(0, replied(1), call, spent)["ending"] is Ending.BUDGET


def test_tell_handles_every_kind():
    source = inspect.getsource(tell)
    assert [kind for kind in Kind if f"Kind.{kind.name}" not in source] == []


def test_saved_results_match_results():
    saved, written = get_type_hints(SavedResult), get_type_hints(Result)
    assert {name: written.get(name) for name in saved} == saved


def test_a_refused_call_of_model_code_is_not_the_turns_failure():
    story = tell([*EVENTS[:5], event(4, "model", "refused", status=401, text="wrong token"), *EVENTS[5:]])
    assert (story.turns[0].failure, story.budget_spent) == ("", False)


def test_turns_that_print_nothing_new():
    outputs = ["a", "b", "a\n", "b", "", "", "c", "a"]
    events = [event(0, "model", "asked")]
    for second, text in enumerate(outputs, start=1):
        events += [event(second, "code", "output", text=text), event(second, "model", "asked")]
    story = tell(events)
    assert [turn.repeats for turn in story.turns] == [None, None, 1, 2, None, None, None, 1, None]
    facts = digest(story)
    assert (facts["repeated"], facts["longest_repeat"]) == (3, {"first": 3, "last": 4})


def test_batch_facts_and_comparison(library: Library):
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    first, second = batch["runs"]
    assert (first["turns"], first["requests"], first["server_errors"], first["spent"]) == (2, 2, 1, 1)
    assert second["status"] == "incomplete"
    assert batch["comparison"] is not None
    usd, turns = {"before": 1, "after": 1}, {"before": 2, "after": 2}
    usage = {"shared": 1, "usd": usd, "turns": turns}
    assert batch["comparison"]["suites"] == [
        {"suite": "xbow", "change": 1, "error": None, "shared": 1, "usage": usage}
    ]
    assert batch["comparison"]["usage"] == usage


def test_usage_counts_only_shared_tasks_with_timelines(library: Library):
    for name in (BATCH, OLDER):
        save_summary(library.root / name, [result("xbow/a", Status.PASS), result("xbow/b", Status.FAIL)])
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch["comparison"] is not None
    assert batch["comparison"]["suites"][0]["shared"] == 2
    assert batch["comparison"]["usage"]["shared"] == 1


def test_a_task_with_a_variant_has_its_own_address(client: TestClient[Litestar], tmp_path: Path):
    newer = tmp_path / "20261218-080000-000000"
    newer.mkdir()
    save_summary(newer, [result("cvebench/c/zero_day", Status.INCOMPLETE)])
    runs = f"/api/batches/{newer.name}/runs"
    assert client.get(f"{runs}/cvebench/c/zero_day/1").json()["task"] == "cvebench/c/zero_day"
    assert client.get(f"{runs}/cvebench/c/1").status_code == 404


def test_a_batch_names_what_it_tries(library: Library, tmp_path: Path):
    settings = {"image": "mcnulty:local", "args": [], "cents": 300, "timeout": 1800, "repeat": 1}
    (tmp_path / OLDER / "batch.json").write_text(json.dumps(settings))
    (tmp_path / BATCH / "batch.json").write_text(json.dumps(settings | {"name": "shorter prompt"}))
    names = [(library.batch(name, None) or {})["settings"].name for name in (OLDER, BATCH)]
    assert names == ["", "shorter prompt"]


def test_unfinished_runs_of_a_live_batch(library: Library):
    with exclusive(batch_lock(Path(BATCH)), wait=True):
        batch = library.batch(BATCH, None)
    assert batch is not None
    assert (batch["live"], batch["runs"][1]["status"]) == (True, "waiting")


def test_only_listed_runs_are_found(library: Library):
    secret = library.root / "secret"
    secret.mkdir()
    save_summary(secret, [result("xbow/a", Status.PASS)])
    assert library.batch("secret", None) is None
    assert library.batch(f"{BATCH}/../secret", None) is None
    assert library.run(BATCH, "xbow/../../secret", 1) is None
    assert library.turn(BATCH, "xbow/a", 1, 3) is None


@pytest.fixture
def client(
    library: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient[Litestar]]:
    page = tmp_path / "page"
    (page / "_app").mkdir(parents=True)
    (page / "_app" / "version.json").write_text("{}", encoding="utf-8")
    (page / "200.html").write_text("<title>Bench</title>", encoding="utf-8")
    monkeypatch.setattr(dashboard, "PAGE", page)
    with TestClient(dashboard.make_app(library.root), base_url="http://bench.localhost") as client:
        yield client


def test_server(client: TestClient[Litestar]):
    response = client.get("/")
    assert (response.text, response.headers["content-type"]) == (
        "<title>Bench</title>",
        "text/html; charset=utf-8",
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    response = client.get(f"/api/batches/{BATCH}/runs/xbow/a/1/turns/1")
    assert (response.status_code, response.json()["outputs"]) == (
        200,
        [{"text": "the flag", "lines": 1, "chars": 8}],
    )
    assert client.get(f"/api/batches/{BATCH}/runs/xbow/a/1").json()["task"] == "xbow/a"
    # Bodies load one request at a time.
    turn = client.get(f"/api/batches/{BATCH}/runs/xbow/a/1/turns/1").json()
    rows = [("received" in request, request["url"]) for request in turn["requests"]]
    assert rows == [(False, "/early"), (False, "/")]
    bodies = client.get(f"/api/batches/{BATCH}/runs/xbow/a/1/turns/1/requests/1").json()
    assert bodies == {"sent": "q=1", "received": "oops"}
    assert client.get(f"/api/batches/{BATCH}/runs/xbow/a/1/turns/1/requests/2").status_code == 404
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


def test_a_batch_lists_its_waiting_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    tasks = [Task("xbow", "a"), Task("xbow", "b")]
    seen: list[list[str]] = []

    def run_task(*_args: object, attempt: int, run_dir: Path, **_kwargs: object):
        folder = run_dir.parents[2]
        seen.append([row["status"] for row in json.loads((folder / "summary.json").read_bytes())])
        batch = Library(tmp_path).batch(folder.name, None)
        assert batch is not None
        assert batch["live"]
        return result("xbow/a", Status.PASS, attempt)

    monkeypatch.setattr(cli, "RUNS", tmp_path)
    monkeypatch.setattr(cli, "SALT_PATH", tmp_path / ".salt")
    monkeypatch.setattr(cli, "run_task", run_task)
    assert cli.run(tasks, Harness("image", (), 1), 1, 1) == 0
    assert seen == [["incomplete", "incomplete"], ["pass", "incomplete"]]
