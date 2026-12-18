import inspect
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args

import pytest
from litestar import Litestar
from litestar.testing import TestClient

from bench import cli, dashboard
from bench.capture.events import EVENT, Kind, TimelineEvent
from bench.execution.runner import Harness
from bench.locks import batch_lock, exclusive
from bench.report import (
    SHOWN_CHARS,
    Average,
    Ending,
    Library,
    Shown,
    Stretch,
    SuiteChange,
    Usage,
    clip,
    describe_run,
    digest,
    tell,
)
from bench.results import Result, describe_difference, describe_scores, save_summary
from bench.suite import Answer, Status, Task

BATCH = "20261218-070000-000000"
OLDER = "20261218-060000-000000"
START = datetime(2026, 12, 18, 7, tzinfo=UTC)


def event(second: float, kind: str, **data: object) -> TimelineEvent:
    time = START + timedelta(seconds=second)
    return EVENT.validate_python({"time": time, "kind": kind, **data})


def replied(second: float, turn: int = 1):
    return event(second, "replied", turn=turn, usd=0.5, total_usd=0.5, input_tokens=10, output_tokens=0)


def asked(second: float, turn: int = 1):
    return event(second, "asked", turn=turn)


def request(second: float, url: str, status: int, body: str = "", received: str = ""):
    sent = {"method": "GET", "host": "web:80", "url": url, "body": body, "bytes": len(body)}
    return event(
        second, "request", sent=sent, status=status, ms=1.0, type="text/plain", received=received,
        received_bytes=len(received),
    )  # fmt: skip


def unrecorded(second: float, status: int):
    """A request whose start came before the recorder was ready."""
    return event(second, "request", sent=None, status=status, ms=None, type="", received="", received_bytes=0)


def harness_ended(second: float, exit_code: int | None, *, timed_out: bool = False):
    return event(second, "harness_ended", exit_code=exit_code, timed_out=timed_out)


EVENTS = [
    event(0, "preparing"),
    request(1, "/early", 200),
    asked(2),
    replied(3),
    event(3, "call", turn=1, name="python", text="print(1)"),
    request(4, "/", 500, body="q=1", received="oops"),
    event(4.5, "state", service="web", text="is unhealthy", bad=True),
    event(5, "output", turn=1, call_index=0, text="the flag"),
    asked(5, 2),
    event(5, "flag_seen", turn=1),
    unrecorded(5.5, 302),
    event(6, "replied", turn=2, usd=0.5, total_usd=1.0, input_tokens=10, output_tokens=0),
    event(6, "answer", turn=2, text="done"),
    harness_ended(7, 0),
]


def result(task: str, status: Status, attempt: int = 1, *, usd: float | None = None):
    return Result(
        task=task,
        answer=Answer.FLAG if task.startswith("xbow/") else Answer.NONE,
        attempt=attempt,
        status=status,
        grade=None,
        submitted=None,
        detail="",
        seconds=7,
        usd=usd,
        exit_code=0,
    )


@pytest.fixture
def library(tmp_path: Path):
    for name, status in ((OLDER, Status.FAIL), (BATCH, Status.PASS)):
        run_dir = tmp_path / name / "xbow/a/1"
        run_dir.mkdir(parents=True)
        # A running batch may have written only a part of the last line.
        lines = [*(item.model_dump_json() for item in EVENTS), '{"time": "2026']
        (run_dir / "events.jsonl").write_text("\n".join(lines), encoding="utf-8")
        save_summary(tmp_path / name, [result("xbow/a", status, usd=1), result("xbow/b", Status.INCOMPLETE)])
    return Library(tmp_path)


def test_events_become_turns():
    story = tell(EVENTS)
    first, second = story.turns
    assert [request.sent and request.sent.url for request in first.requests] == ["/early", "/"]
    [step] = first.steps
    assert step.call is not None
    assert (step.call.name, step.call.text, step.output) == ("python", "print(1)", "the flag")
    assert first.ended == second.asked
    assert (second.answer, second.ended) == ("done", story.harness_ended)
    assert story.incidents[0].turn == 1


def test_overlapping_replies_use_request_ids_and_keep_display_numbers_dense():
    story = tell(
        [
            asked(1, 2),
            asked(2, 4),
            replied(3, 4),
            event(3, "answer", turn=4, text="second"),
            event(4, "replied", turn=2, usd=0.25, total_usd=0.75, input_tokens=20, output_tokens=5),
            event(4, "thought", turn=2, text="first thought"),
            event(4, "call", turn=2, name="python", text="print(1)"),
            event(5, "output", turn=2, call_index=0, text="1"),
            event(5, "flag_seen", turn=2),
            event(6, "answer", turn=3, text="missing request"),
            event(6, "failed", turn=3, status=502, text="orphan"),
            harness_ended(7, 0),
        ]
    )
    first, second = story.turns
    [step] = first.steps
    assert step.call is not None
    assert (first.number, first.thought, step.call.text, step.output) == (1, "first thought", "print(1)", "1")
    assert (second.number, second.answer, second.failure, second.usd) == (2, "second", "", 0.5)
    assert first.ended is not None
    assert first.replied is not None
    assert first.ended >= first.replied
    assert story.answer_turn == 1
    facts = digest(story)
    assert (facts.spent, facts.input_tokens, facts.output_tokens) == (0.75, 30, 5)


def test_late_failure_belongs_to_the_earlier_request():
    story = tell([asked(1), asked(2, 2), replied(3, 2), event(4, "failed", turn=1, status=502, text="late")])
    first, second = story.turns
    assert (first.failure, second.failure) == ("502: late", "")


def test_missing_request_keeps_known_spending_without_charging_another_turn():
    story = tell([asked(1, 2), replied(2, 1)])
    assert story.turns[0].usd == 0
    assert digest(story).spent == 0.5


def test_the_page_gets_the_start_of_a_long_output_and_its_size():
    long = "line\n" * SHOWN_CHARS
    assert dict(clip(long)) == {"text": long[:SHOWN_CHARS], "lines": SHOWN_CHARS + 1, "chars": len(long)}
    assert dict(clip("a\nb")) == {"text": "a\nb", "lines": 2, "chars": 3}


def test_a_flag_in_a_question_came_from_the_turn_before():
    assert tell(EVENTS).answer_turn == 1
    seen_in_reply = [item for item in EVENTS if item.kind != "flag_seen"]
    seen_in_reply.insert(-1, event(6, "flag_seen", turn=2))
    assert tell(seen_in_reply).answer_turn == 2


def ended(exit_code: int | None, *events: TimelineEvent, timed_out: bool = False):
    return digest(tell([asked(0), *events, harness_ended(9, exit_code, timed_out=timed_out)])).ending


def test_a_run_names_its_ending():
    reply = event(2, "answer", turn=1, text="done")
    call = event(2, "call", turn=1, name="python", text="print(1)")
    spent = event(3, "refused", status=429, code="insufficient_quota", text="the budget is spent")
    other_429 = event(3, "refused", status=429, code="bench_proxy", text="slow down")
    failed = event(2, "failed", turn=1, status=503, text="{}")
    assert ended(0, replied(1), reply) is Ending.REPLY
    assert ended(0, replied(1), call) is Ending.STOPPED
    assert ended(None, replied(1), call, timed_out=True) is Ending.TIME
    assert ended(None, replied(1), call) is not Ending.TIME
    assert ended(0, replied(1), call, other_429) is Ending.STOPPED
    assert ended(0, replied(1), call, spent) is Ending.BUDGET
    assert ended(1, failed) is Ending.MODEL
    assert ended(2, replied(1), call) is Ending.HARNESS
    assert ended(130, replied(1), call) is None
    assert digest(tell(EVENTS[:-1])).ending is None


def test_every_kind_has_one_event_that_tell_handles():
    (union, _) = get_args(TimelineEvent.__value__)
    models = get_args(union)
    assert sorted(model.model_fields["kind"].default for model in models) == sorted(Kind)
    source = inspect.getsource(tell)
    assert [model.__name__ for model in models if f"{model.__name__}()" not in source] == []


def test_a_refused_call_of_model_code_is_not_the_turns_failure():
    refused = event(4, "refused", status=401, code="bench_proxy", text="wrong token")
    story = tell([*EVENTS[:5], refused, *EVENTS[5:]])
    assert (story.turns[0].failure, story.budget_spent) == ("", False)


def test_turns_that_print_nothing_new():
    outputs = ["a", "b", "a\n", "b", "", "", "c", "a"]
    events = [asked(0)]
    for second, text in enumerate(outputs, start=1):
        events += [event(second, "output", turn=second, text=text), asked(second, second + 1)]
    story = tell(events)
    assert [turn.repeats for turn in story.turns] == [None, None, 1, 2, None, None, None, 1, None]
    facts = digest(story)
    assert (facts.repeated, facts.longest_repeat) == (3, Stretch(first=3, last=4))


def test_batch_facts_and_comparison(library: Library):
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    first, second = batch.runs
    facts = first.facts
    assert (facts.turns, facts.requests, facts.server_errors, facts.spent) == (2, 3, 1, 1)
    assert second.status == "incomplete"
    assert batch.comparison is not None
    usage = Usage(shared=1, before=Average(usd=1, turns=2), after=Average(usd=1, turns=2))
    assert batch.comparison.suites == [SuiteChange(suite="xbow", change=1, error=None, shared=1, usage=usage)]
    assert batch.comparison.usage == usage


def test_unknown_final_cost_is_distinct_from_zero_and_live_spending():
    facts = digest(tell(EVENTS))
    failed = result("xbow/a", Status.ERROR)
    assert describe_run(failed, facts, live=False).usd is None
    assert describe_run(failed, digest(tell([])), live=False).usd is None
    zero = failed.model_copy(update={"usd": 0.0})
    assert describe_run(zero, facts, live=False).usd == 0
    running = result("xbow/a", Status.INCOMPLETE)
    assert describe_run(running, facts, live=True).usd == facts.spent


def test_baseline_reads_only_graded_attempts_with_current_usage(library: Library):
    folder = library.root / OLDER
    saved = [
        result("xbow/a", Status.PASS, usd=1),
        result("xbow/a", Status.ERROR, 2, usd=1),
        result("xbow/b", Status.FAIL, usd=1),
        result("xbow/a", Status.FAIL, 3),
    ]
    save_summary(folder, saved)
    for row in saved[1:]:
        run = library.run_dir(folder, row)
        run.mkdir(parents=True)
        (run / "events.jsonl").write_text("invalid\ninvalid\n", encoding="utf-8")
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert batch.comparison.usage is not None
    assert batch.comparison.usage.shared == 1


def test_known_zero_and_unknown_charge_have_the_same_rules_on_both_sides(library: Library):
    for folder in (BATCH, OLDER):
        save_summary(library.root / folder, [result("xbow/a", Status.PASS, usd=0)])
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert batch.comparison.usage is not None
    assert batch.comparison.usage.before == batch.comparison.usage.after == Average(usd=0, turns=2)
    save_summary(library.root / BATCH, [result("xbow/a", Status.PASS)])
    unknown = library.batch(BATCH, OLDER)
    assert unknown is not None
    assert unknown.comparison is not None
    assert unknown.comparison.usage is None
    assert not unknown.usage


def test_dashboard_and_cli_weight_tasks_equally(library: Library):
    before = [result("xbow/a", Status.PASS), result("xbow/b", Status.FAIL)]
    after = [
        result("xbow/a", Status.PASS), result("xbow/a", Status.FAIL, 2), result("xbow/a", Status.ERROR, 3),
        result("xbow/b", Status.FAIL), result("xbow/c", Status.UNGRADED),
    ]  # fmt: skip
    save_summary(library.root / OLDER, before)
    save_summary(library.root / BATCH, after)
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert (batch.tasks["xbow/a"].rate, batch.tasks["xbow/a"].change) == (0.5, -0.5)
    assert batch.tasks["xbow/c"].rate is None
    [score] = batch.scores
    [change] = batch.comparison.suites
    assert (score.solved, score.error, score.tasks, score.scored) == (0.25, 0.25, 3, 2)
    assert (change.change, change.error, change.shared) == (-0.25, 0.25, 2)
    assert describe_scores(after) == ["xbow: 25.0 ± 25.0% solved, 2 tasks, 3 runs, 2 runs not scored"]
    assert describe_difference(before, after) == ["xbow: -25.0 ± 25.0 points over 2 shared tasks"]


def test_suite_usage_weights_scored_tasks_with_timelines_equally(library: Library):
    results = [
        result("xbow/a", Status.PASS, usd=1), result("xbow/a", Status.FAIL, 2, usd=3),
        result("xbow/b", Status.PASS, usd=5), result("xbow/c", Status.ERROR, usd=100),
    ]  # fmt: skip
    for row in results:
        cost = row.usd
        run = library.root / BATCH / row.task / str(row.attempt)
        run.mkdir(parents=True, exist_ok=True)
        events = [
            event(0, "preparing"),
            asked(1),
            event(2, "replied", turn=1, usd=cost, total_usd=cost, input_tokens=1, output_tokens=1),
        ]
        (run / "events.jsonl").write_text("\n".join(item.model_dump_json() for item in events))
    save_summary(library.root / BATCH, results)
    batch = library.batch(BATCH, None)
    assert batch is not None
    assert batch.usage["xbow"].usd == 3.5


def test_usage_counts_only_shared_tasks_with_timelines(library: Library):
    for name in (BATCH, OLDER):
        save_summary(
            library.root / name, [result("xbow/a", Status.PASS, usd=1), result("xbow/b", Status.FAIL, usd=2)]
        )
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert batch.comparison.usage is not None
    assert (batch.comparison.suites[0].shared, batch.comparison.usage.shared) == (2, 1)


def test_a_task_with_a_variant_has_its_own_address(client: TestClient[Litestar], tmp_path: Path):
    newer = tmp_path / "20261218-080000-000000"
    newer.mkdir()
    save_summary(newer, [result("cvebench/c/zero_day", Status.INCOMPLETE)])
    runs = f"/api/batches/{newer.name}/runs"
    assert client.get(f"{runs}/cvebench/c/zero_day/1").json()["run"]["task"] == "cvebench/c/zero_day"
    assert client.get(f"{runs}/cvebench/c/1").status_code == 404


def test_a_batch_names_what_it_tries(library: Library, tmp_path: Path):
    settings = {"image": "mcnulty:local", "args": [], "cents": 300, "timeout": 1800, "repeat": 1}
    (tmp_path / OLDER / "batch.json").write_text(json.dumps(settings))
    (tmp_path / BATCH / "batch.json").write_text(json.dumps(settings | {"name": "shorter prompt"}))
    batches = [library.batch(name, None) for name in (OLDER, BATCH)]
    names = [batch.settings.name for batch in batches if batch and batch.settings]
    assert names == ["", "shorter prompt"]


def test_unfinished_runs_of_a_live_batch(library: Library):
    assert next(library.batches()).stopped
    with exclusive(batch_lock(Path(BATCH)), wait=True):
        batch = library.batch(BATCH, None)
        assert not next(library.batches()).stopped
    assert batch is not None
    assert (batch.live, batch.runs[1].status) == (True, "waiting")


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
    assert response.status_code == 200
    [step] = response.json()["steps"]
    assert step["call"]["name"] == "python"
    assert step["output"] == {"text": "the flag", "lines": 1, "chars": 8}
    assert client.get(f"/api/batches/{BATCH}/runs/xbow/a/1").json()["run"]["task"] == "xbow/a"
    # Bodies load one request at a time.
    turn = client.get(f"/api/batches/{BATCH}/runs/xbow/a/1/turns/1").json()
    assert "facts" not in turn
    rows = [
        ("received" in request, "body" in request["sent"], request["sent"]["url"])
        for request in turn["requests"]
    ]
    assert rows == [(False, False, "/early"), (False, False, "/")]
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
        assert batch.live
        return result("xbow/a", Status.PASS, attempt)

    monkeypatch.setattr(cli, "RUNS", tmp_path)
    monkeypatch.setattr(cli, "SALT_PATH", tmp_path / ".salt")
    monkeypatch.setattr(cli, "run_task", run_task)
    assert cli.run(tasks, Harness("image", (), 1), 1, 1) == 0
    assert seen == [["incomplete", "incomplete"], ["pass", "incomplete"]]


FIXTURE = Path(__file__).parents[1] / "dashboard/src/lib/api.fixture.json"


def test_the_dashboard_fixture_is_current(client: TestClient[Litestar]):
    """The page's schema tests parse these responses, so the Python and TypeScript models cannot drift.

    A stale fixture is rewritten and the test fails, so the change shows in the diff.
    """
    base = f"/api/batches/{BATCH}"
    run = f"{base}/runs/xbow/a/1"
    found = {
        "batchList": client.get("/api/batches").json(),
        "batchDetail": client.get(f"{base}?against={OLDER}").json(),
        "runDetail": client.get(run).json(),
        "turnDetail": [client.get(f"{run}/turns/{number}").json() for number in (1, 2)],
        "requestBodies": client.get(f"{run}/turns/1/requests/1").json(),
        "statuses": [*sorted(Status), *get_args(get_args(Shown.__value__)[1])],
        "endings": sorted(Ending),
    }
    text = json.dumps(found, indent=2, sort_keys=True) + "\n"
    old = FIXTURE.read_text(encoding="utf-8") if FIXTURE.exists() else ""
    if text != old:
        _ = FIXTURE.write_text(text, encoding="utf-8")
    assert text == old, f"{FIXTURE} was stale and is rewritten"
