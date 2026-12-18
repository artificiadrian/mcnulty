import json
from pathlib import Path

import pytest

from bench import cli
from bench.results import (
    Result,
    describe_difference,
    describe_scores,
    load_summary,
    save_summary,
    spending,
)
from bench.suite import Status


def results(task: str, *statuses: Status):
    return [
        Result(
            task=task, attempt=n, status=status, grade=None, submitted=None, detail="", seconds=1, exit_code=0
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
    assert spending("") == 0
    assert spending("\n".join([request, reply])) == 0
    for reason, rows in (
        ("missing response", [request]),
        ("unmatched model response", [reply]),
        ("expected model request", [request, request, reply]),
        ("unmatched model response", [request, reply, reply]),
        ("unmatched model response", [request, json.dumps(dict(response, model="other"))]),
        ("spending disagrees", [request, json.dumps(dict(response, spent=1))]),
    ):
        with pytest.raises(ValueError, match=reason):
            spending("\n".join(rows))
