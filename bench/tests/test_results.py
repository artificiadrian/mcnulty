import json
import subprocess
from dataclasses import asdict
from io import StringIO
from pathlib import Path

import pytest

from bench import cli
from bench.dashboard.report import Library, conditions
from bench.proxy.records import ROW
from bench.results import (
    Batch,
    Exclusions,
    Result,
    Revision,
    describe_difference,
    describe_scores,
    ledger,
    load_summary,
    save_summary,
    scores,
    snapshot,
    write_json,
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
    [difference] = scores(AFTER, BEFORE).differences
    assert describe_difference(difference) == "xbow: 25.0% → 75.0%, +50.0 ± 0.0 points over 2 shared tasks"


def test_paired_score_and_exclusions_are_symmetric():
    before = [
        *results("s/a", Status.PASS, Status.PASS),
        *results("s/b", Status.FAIL),
        *results("s/c", Status.ERROR),
        *results("s/d", Status.FAIL),
        *results("s/removed", Status.FAIL),
    ]
    after = [
        *results("s/a", Status.FAIL),
        *results("s/b", Status.FAIL),
        *results("s/c", Status.ERROR),
        *results("s/d", Status.INCOMPLETE),
        *(results(f"s/new{i}", Status.PASS)[0] for i in range(8)),
    ]
    scored = scores(after, before)
    assert scored.suites[0].solved == 0.8
    [forward] = scored.differences
    assert (forward.before, forward.after, forward.change, forward.shared) == (0.5, 0, -0.5, 2)
    assert (forward.before_runs, forward.after_runs) == (3, 2)
    assert scored.exclusions == (
        Exclusions(suite="s", baseline_only=1, batch_only=8, baseline_unscored=1, batch_unscored=2),
    )
    [back] = scores(before, after).differences
    assert (back.before, back.after, back.change) == (forward.after, forward.before, -forward.change)


def test_compare_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    for name, batch in (("before", BEFORE), ("after", AFTER)):
        (tmp_path / name).mkdir()
        save_summary(tmp_path / name, batch)
    assert [run.status for run in load_summary(tmp_path / "before")] == [run.status for run in BEFORE]
    monkeypatch.setattr("sys.argv", ["bench", "compare", str(tmp_path / "before"), str(tmp_path / "after")])
    assert not cli.main()
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "xbow: 25.0% → 75.0%, +50.0 ± 0.0 points over 2 shared tasks"
    assert "  Cost unavailable on 2 shared tasks (0/4 → 0/4)" in lines
    assert "  Turns unavailable on 2 shared tasks (0/4 → 0/4)" in lines
    assert "nua exclusions: 1 baseline only, 0 batch only, shared but unscored 0 baseline, 0 batch" in lines
    assert "Settings unknown → unknown" in lines
    assert "Image IDs unknown → unknown" in lines


@pytest.mark.parametrize("status", [Status.FAIL, Status.PASS])
def test_duplicate_attempt_is_rejected(tmp_path: Path, status: Status):
    folder = tmp_path / "20261218-121212-000000"
    folder.mkdir()
    save_summary(folder, results("s/a", Status.PASS) + results("s/a", status))
    with pytest.raises(ValueError, match="duplicate attempt"):
        load_summary(folder)
    assert Library(tmp_path).batch(folder.name, None) is None


def test_checkout_revision_uses_observed_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli, "CHECKOUTS", tmp_path)
    root = tmp_path / "xbow"
    root.mkdir()
    assert cli.checkout_revision("xbow") is None
    (root / ".git").mkdir()

    def git(args: list[str], *, cwd: Path, **_kwargs: object):
        assert args == ["git", "--git-dir=.git", "rev-parse", "--verify", "HEAD^{commit}"]
        assert cwd == root
        return subprocess.CompletedProcess(args, 0, stdout="e" * 40 + "\n")

    monkeypatch.setattr(subprocess, "run", git)
    assert cli.checkout_revision("xbow") == "e" * 40


def test_same_image_tag_can_cover_different_builds(tmp_path: Path):
    left = Batch("agent", (), 50, 20, 1, runtime="", revisions=(Revision("s", "a" * 40),))
    right = Batch("agent", ("private",), 100, 30, 2, runtime="runsc", revisions=(Revision("s", "b" * 40),))
    for name, batch, ids in (("before", left, ["old"]), ("after", right, ["new", "newer"])):
        folder = tmp_path / name
        folder.mkdir()
        write_json(folder / "batch.json", asdict(batch))
        rows = results("s/a", *([Status.PASS] * len(ids)))
        save_summary(
            folder, [row.model_copy(update={"image": image}) for row, image in zip(rows, ids, strict=True)]
        )
    before, after = snapshot(tmp_path / "before"), snapshot(tmp_path / "after")
    batch = Library(tmp_path).describe(after, before)
    assert batch.settings == right
    assert batch.comparison
    assert batch.comparison.conditions == (
        "Budget in cents 50 → 100",
        "Timeout in seconds 20.0 → 30.0",
        "Repeats 1 → 2",
        "Runtime Docker default → runsc",
        "Harness arguments differ",
        f"s commit {'a' * 40} → {'b' * 40}",
        "Image IDs old → mixed new, newer",
    )
    assert list(conditions(after, after, right)) == ["Image IDs mixed new, newer → mixed new, newer"]


def test_excluded_tasks_are_not_selected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli, "CHECKOUTS", tmp_path)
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


@pytest.mark.parametrize(
    "bad",
    [
        {"answer_present": False, "submitted": True},
        {"grade": Status.FAIL},
        {"status": Status.FAIL, "submitted": True},
    ],
)
def test_contradictory_summary_and_recovery(tmp_path: Path, bad: dict[str, object]):
    [complete] = results("s/a", Status.PASS)
    invalid = complete.model_copy(update=bad)
    save_summary(tmp_path, [invalid])
    with pytest.raises(ValueError, match=r"missing answer|disagrees with grade|submitted flag"):
        load_summary(tmp_path)
    waiting = results("s/a", Status.INCOMPLETE)
    save_summary(tmp_path, waiting)
    folder = tmp_path / "s/a/1"
    folder.mkdir(parents=True)
    write_json(folder / "result.json", invalid.model_dump(mode="json"))
    assert list(load_summary(tmp_path)) == waiting


@pytest.mark.parametrize("field", ["seconds", "usd"])
@pytest.mark.parametrize("bad", [-1, float("inf"), float("nan")])
def test_invalid_saved_measurements(field: str, bad: float):
    [complete] = results("s/a", Status.PASS)
    with pytest.raises(ValueError, match=field):
        Result.model_validate(complete.model_dump() | {field: bad})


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
