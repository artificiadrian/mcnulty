import json
from io import StringIO
from pathlib import Path

import pytest

from bench import cli
from bench.proxy.records import ROW
from bench.results import (
    Result,
    describe_difference,
    describe_scores,
    ledger,
    load_summary,
    save_summary,
)
from bench.suites.base import Answer, Status


def results(task: str, *statuses: Status):
    return [
        Result(
            task=task,
            answer=Answer.FLAG,
            attempt=n,
            status=status,
            grade=None,
            submitted=None,
            detail="",
            seconds=1,
            exit_code=0,
        )
        for n, status in enumerate(statuses, start=1)
    ]


# Task a passes half its scored runs, b none. The error counts for neither, and nua has no grader.
BEFORE = [
    *results("xbow/a", Status.PASS, Status.FAIL, Status.ERROR),
    *results("xbow/b", Status.FAIL, Status.FAIL),
    *results("argus/c", Status.PASS),
    *results("nua/d", Status.UNGRADED),
]
AFTER = [
    *results("xbow/a", Status.PASS, Status.PASS),
    *results("xbow/b", Status.FAIL, Status.PASS),
    *results("xbow/only-here", Status.PASS),
    *results("argus/c", Status.ERROR),
]


def test_scores_count_only_pass_and_fail_per_suite():
    assert describe_scores(BEFORE) == [
        "xbow: 25.0 ± 25.0% solved, 2 tasks, 4 runs, 1 runs not scored",
        "argus: 100.0% solved, 1 tasks, 1 runs",
        "nua: no score, 1 runs not scored",
    ]


def test_difference_uses_tasks_scored_in_both():
    assert describe_difference(BEFORE, AFTER) == ["xbow: +50.0 ± 0.0 points over 2 shared tasks"]


def test_compare_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    for name, batch in (("before", BEFORE), ("after", AFTER)):
        (tmp_path / name).mkdir()
        save_summary(tmp_path / name, batch)
    assert [run.status for run in load_summary(tmp_path / "before")] == [run.status for run in BEFORE]
    monkeypatch.setattr("sys.argv", ["bench", "compare", str(tmp_path / "before"), str(tmp_path / "after")])
    assert not cli.main()
    assert capsys.readouterr().out == "xbow: +50.0 ± 0.0 points over 2 shared tasks\n"


def test_excluded_tasks_are_not_selected():
    with pytest.raises(SystemExit, match="no task matches"):
        cli.selected(["arithmetic"], ["arithmetic/product"])


def test_proxy_accounting_requires_complete_matching_pairs():
    fields = dict(id=1, path="/", provider="openai", api="responses", model="m", time="2026-01-01T00:00:00Z")
    request = json.dumps(dict(fields, event="request", request={"model": "m"}))
    response = dict(fields, event="response", response="error", status=502, usage=None, cost=0, spent=0)
    reply = json.dumps(response)
    assert ledger([], projected=0).usd == 0
    assert ledger([request, reply], projected=0).usd == 0
    for reason, rows in (
        ("missing response", [request]),
        ("unmatched model response", [reply]),
        ("unmatched model response", [request, json.dumps(dict(response, id=2))]),
        ("expected model request", [request, request, reply]),
        ("unmatched model response", [request, reply, reply]),
        ("unmatched model response", [request, json.dumps(dict(response, provider="groq"))]),
        ("unmatched model response", [request, json.dumps(dict(response, api="chat"))]),
        ("unmatched model response", [request, json.dumps(dict(response, path="/other"))]),
        ("unmatched model response", [request, json.dumps(dict(response, model="other"))]),
        ("spending disagrees", [request, json.dumps(dict(response, spent=1))]),
    ):
        with pytest.raises(ValueError, match=reason):
            ledger(rows, projected=0)


def test_ledger_matches_out_of_order_replies_across_the_replay_boundary():
    fields = dict(path="/", provider="openai", api="responses", model="m", time="2026-01-01T00:00:00Z")
    request = dict(fields, event="request", request={"model": "m"})
    usage = dict(inputs=1, cached=0, written=0, outputs=1)
    reply = dict(fields, event="response", response={}, status=200, usage=usage, cost=7)
    requests = [json.dumps(dict(request, id=i)) for i in (1, 2)]
    with pytest.raises(ValueError, match="missing response for model request 1"):
        ledger(requests, projected=0)
    replies = [json.dumps(dict(reply, id=2, spent=7)), json.dumps(dict(reply, id=1, spent=14))]
    lines = requests + replies
    for cut in range(len(lines) + 1):
        verified = ledger(lines, projected=cut)
        assert verified.usd == 14e-9
        assert tuple(verified.suffix(lines)) == tuple(ROW.validate_json(line) for line in lines[cut:])


def test_ledger_memory_is_independent_of_missed_body_count():
    import tracemalloc

    fields = dict(path="/", provider="openai", api="responses", model="m", time="2026-01-01T00:00:00Z")
    request = dict(fields, event="request", request={"model": "m", "text": "a" * 32768})
    reply = dict(fields, event="response", response="error", status=502, usage=None, cost=0, spent=0)
    lines = (json.dumps(dict(row, id=i)) for i in range(1, 257) for row in (request, reply))
    tracemalloc.start()
    try:
        assert ledger(lines, projected=0).count == 512
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 2 * 1024**2


def test_unicode_in_proxy_records():
    fields = dict(id=1, path="/", provider="openai", api="responses", model="m", time="2026-01-01T00:00:00Z")
    request = dict(fields, event="request", request={"model": "m", "text": "a\u2028b"})
    usage = dict(inputs=1, cached=0, written=0, outputs=1)
    reply = dict(
        fields, event="response", response={"text": "c\u2029d"}, status=200, usage=usage, cost=7, spent=7
    )
    log = "\n".join(json.dumps(row, ensure_ascii=False) for row in (request, reply))
    assert ledger(StringIO(log), projected=0).usd == 7e-9
    verified = ledger(StringIO(log), projected=1)
    assert verified.usd == 7e-9
    assert [row.event for row in verified.suffix(StringIO(log))] == ["response"]


def test_one_snapshot(monkeypatch: pytest.MonkeyPatch):
    from bench.suites.base import Task

    tasks = [Task("s", "b"), Task("s", "a"), Task("s", "c")]
    discoveries = iter([tasks, []])
    monkeypatch.setattr(cli, "all_tasks", lambda: next(discoveries))
    assert cli.selected(["s", "s/b"], ["s/a"]) == [tasks[0], tasks[2]]


def test_stopped_batch_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from bench.dashboard.report import Library
    from bench.results import write_json

    folder = tmp_path / "20261218-121212-000000"
    waiting = results("xbow/a", Status.INCOMPLETE, Status.INCOMPLETE, Status.INCOMPLETE)
    path = folder / "xbow/a/1/result.json"
    path.parent.mkdir(parents=True)
    save_summary(folder, waiting)
    summary = (folder / "summary.json").read_bytes()
    [done] = results("xbow/a", Status.PASS)
    write_json(path, done.model_dump(mode="json"))
    wrong = folder / "xbow/a/2"
    wrong.mkdir()
    write_json(wrong / "result.json", done.model_dump(mode="json"))
    with cli.exclusive(cli.batch_lock(folder), wait=True):
        assert list(load_summary(folder)) == waiting
    monkeypatch.setattr(cli.SUITES["xbow"], "answer", Answer.TEXT)
    assert list(load_summary(folder)) == [done, *waiting[1:]]
    batch = Library(tmp_path).batch(folder.name, None)
    assert batch
    assert [row.status for row in batch.runs] == ["pass", "incomplete", "incomplete"]
    assert all(row.has_flag for row in batch.runs)
    assert (folder / "summary.json").read_bytes() == summary
    path.unlink()
    path.symlink_to(wrong / "result.json")
    assert list(load_summary(folder)) == waiting


@pytest.mark.parametrize("task", ["../a", "s/../a", "/bad", "a//b", "s/a/b/c"])
def test_invalid_saved_path(task: str):
    with pytest.raises(ValueError, match="task"):
        results(task, Status.PASS)
