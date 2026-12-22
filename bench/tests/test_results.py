import json
import subprocess
from dataclasses import asdict, replace
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from bench import cli, paths
from bench.checkouts import checkout_revision
from bench.dashboard.report import SETTINGS, Library, conditions, settings_changes
from bench.delivery import delivery
from bench.locks import batch_lock, exclusive
from bench.proxy.records import ROW
from bench.results import (
    BATCH_NAME,
    Batch,
    Exclusions,
    Result,
    Revision,
    Snapshot,
    batch_name,
    describe_difference,
    describe_scores,
    incomplete,
    ledger,
    load_summary,
    points,
    save_summary,
    scores,
    snapshot,
    write_json,
)
from bench.suites.base import Answer, Status, Task
from bench.suites.grading import ExactText


def results(task: str, *statuses: Status, has_grader: bool | None = True):
    return [
        Result(
            task=task,
            answer=Answer.FLAG,
            has_grader=has_grader,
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
    *results("nua/d", Status.UNGRADED, has_grader=False),
]
AFTER = [
    *results("xbow/a", Status.PASS, Status.PASS),
    *results("xbow/b", Status.FAIL, Status.PASS),
    *results("xbow/only-here", Status.PASS),
    *results("argus/c", Status.ERROR),
]


def test_points_preserve_small_changes():
    assert [points(n, None, "+") for n in (-1 / 2400, 0, 1 / 2400)] == ["-0.04", "+0.0", "+0.04"]


def test_scores_count_only_pass_and_fail_per_suite():
    assert describe_scores(BEFORE) == [
        "xbow: 25.0 ± 25.0% solved (SE across tasks), 2 tasks, 4 runs, 1 runs not scored",
        "argus: 100.0% solved, 1 tasks, 1 runs",
        "nua: no score, 1 runs not scored",
    ]


def test_difference_uses_tasks_scored_in_both():
    [difference] = scores(AFTER, BEFORE).differences
    assert (
        describe_difference(difference)
        == "xbow: 25.0% → 75.0%, +50.0 ± 0.0 points over 2 shared scored tasks (SE across tasks)"
    )


def test_balanced_gains_and_losses_are_a_tie():
    mixed = [row for task in "abc" for row in results(f"s/{task}", Status.PASS, Status.FAIL, Status.FAIL)]
    split = [
        row
        for task in "abc"
        for row in results(f"s/{task}", *([Status.PASS if task == "a" else Status.FAIL] * 3))
    ]
    for left, right in ((mixed, split), (split, mixed)):
        [difference] = scores(left, right).differences
        assert difference.before == difference.after == 1 / 3
        assert difference.change == 0
        assert difference.error == pytest.approx(1 / 3)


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


def test_sensitivity_includes_wholly_unscored_shared_tasks_with_different_repeats(tmp_path: Path):
    old = Batch("agent", (), 50, 20, 2)
    new = Batch("agent", (), 50, 20, 3)
    before = Snapshot(
        tmp_path,
        (
            *results("xbow/a", Status.PASS, Status.FAIL),
            *results("xbow/b", Status.CANCELLED, Status.INCOMPLETE),
            *results("xbow/removed", Status.ERROR, Status.ERROR),
        ),
        live=False,
    )
    after = Snapshot(
        tmp_path,
        (
            *results("xbow/added", Status.INCOMPLETE, Status.INCOMPLETE, Status.INCOMPLETE),
            *results("xbow/b", Status.FAIL, Status.PASS, Status.PASS),
            *reversed(results("xbow/a", Status.PASS, Status.PASS, Status.ERROR)),
        ),
        live=False,
    )
    [pair] = scores(after.rows, before.rows).differences
    assert pair.shared == 1
    assert pair.change == 0.5
    [change] = delivery(before, after, old, new)
    assert (change.suite, change.shared) == ("xbow", 2)
    assert (change.before.spending.runs, change.after.spending.runs) == (4, 6)
    assert (change.before.gaps, change.after.gaps) == (2, 1)
    # Baseline ranges from 1/4 to 3/4. Candidate ranges from 4/6 to 5/6.
    assert change.bounds
    assert change.bounds.low == pytest.approx(-1 / 12)
    assert change.bounds.high == pytest.approx(7 / 12)
    [reverse] = delivery(after, before, new, old)
    assert reverse.bounds
    assert reverse.bounds.low == -change.bounds.high
    assert reverse.bounds.high == -change.bounds.low


def test_sensitivity_keeps_all_errors_as_gaps_even_with_known_grades(tmp_path: Path):
    config = Batch("agent", (), 1, 1, 1)
    [failed] = results("argus/a", Status.ERROR)
    excluded = failed.model_copy(update={"grade": Status.PASS})
    batch = Snapshot(tmp_path, (excluded,), live=False)
    [change] = delivery(batch, batch, config, config)
    assert change.bounds
    assert (change.bounds.low, change.bounds.high) == (-1, 1)


def test_delivery_skips_live_and_ungraded_and_omits_bounds_without_gaps(tmp_path: Path):
    config = Batch("agent", (), 1, 1, 1)
    ungraded = incomplete(Task("nua", "b"), 1, cli.SUITES["nua"])
    assert ungraded.has_grader is False
    done = Snapshot(tmp_path, (*results("xbow/a", Status.PASS), ungraded), live=False)
    [item] = delivery(done, done, config, config)
    assert item.suite == "xbow"
    assert item.planned
    assert item.bounds is None
    live = Snapshot(tmp_path, tuple(results("xbow/a", Status.INCOMPLETE)), live=True)
    assert delivery(done, live, config, config) == ()
    assert delivery(live, done, config, config) == ()


def test_sensitivity_requires_a_known_consistent_plan_for_bounds(tmp_path: Path):
    config = Batch("agent", (), 1, 1, 1)
    gap = incomplete(Task("xbow", "a"), 1, cli.SUITES["xbow"])
    assert gap.has_grader is True
    baseline = Snapshot(tmp_path, (gap,), live=False)
    for row, settings in (
        (gap, None),
        (gap, Batch("agent", (), 1, 1, 2)),
        (gap.model_copy(update={"attempt": 2}), config),
        (gap.model_copy(update={"answer": Answer.TEXT}), config),
        (gap.model_copy(update={"grade": Status.UNGRADED}), config),
        (gap.model_copy(update={"has_grader": False}), config),
        (Result.model_validate(gap.model_dump(exclude={"has_grader"})), config),
    ):
        batch = Snapshot(tmp_path, (row,), live=False)
        [change] = delivery(baseline, batch, config, settings)
        assert change.before.gaps == change.after.gaps == 1
        assert not change.planned
        assert change.bounds is None


@pytest.mark.parametrize("field", ["submitted", "answer_present", "timed_out"])
@pytest.mark.parametrize("value", ["false", "yes", 0, 1])
def test_verdict_booleans_are_strict(field: str, value: object):
    [passed] = results("s/a", Status.PASS)
    with pytest.raises(ValueError, match=field):
        Result.model_validate(passed.model_dump() | {field: value})


def test_valid_timeouts_and_failed_harnesses_keep_their_grades():
    [passed] = results("s/a", Status.PASS)
    data = passed.model_dump(exclude={"answer_present"}) | {"grade": Status.PASS}
    timeout = Result.model_validate(data | {"timed_out": True, "exit_code": None})
    failure = Result.model_validate(data | {"status": Status.ERROR, "exit_code": 137})
    assert timeout.status == failure.grade == Status.PASS
    assert timeout.answer_present is None
    assert failure.status == Status.ERROR


def test_recovery_preserves_the_pinned_image(tmp_path: Path):
    planned = incomplete(Task("xbow", "a"), 1, cli.SUITES["xbow"], image="original")
    save_summary(tmp_path, [planned])
    path = tmp_path / planned.task / "1/result.json"
    path.parent.mkdir(parents=True)
    [other] = results("xbow/a", Status.PASS)
    write_json(path, other.model_dump(mode="json") | {"image": "different"})
    assert load_summary(tmp_path) == (planned,)
    write_json(path, other.model_dump(mode="json") | {"image": "original"})
    assert load_summary(tmp_path)[0].status == Status.PASS


def test_recovery_requires_matching_grader_policy(tmp_path: Path):
    planned = incomplete(Task("xbow", "a"), 1, cli.SUITES["xbow"])
    save_summary(tmp_path, [planned])
    path = tmp_path / planned.task / "1/result.json"
    path.parent.mkdir(parents=True)
    [other] = results("xbow/a", Status.ERROR, has_grader=False)
    write_json(path, other.model_dump(mode="json"))
    assert load_summary(tmp_path) == (planned,)
    with pytest.raises(ValueError, match="has_grader"):
        Result.model_validate(planned.model_dump() | {"has_grader": "false"})


def test_compare_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    for name, batch in (("before", BEFORE), ("after", AFTER)):
        (tmp_path / name).mkdir()
        save_summary(tmp_path / name, batch)
    assert [run.status for run in load_summary(tmp_path / "before")] == [run.status for run in BEFORE]
    monkeypatch.setattr("sys.argv", ["bench", "compare", str(tmp_path / "before"), str(tmp_path / "after")])
    assert not cli.main()
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "xbow: 25.0% → 75.0%, +50.0 ± 0.0 points over 2 shared scored tasks (SE across tasks)"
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
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    root = tmp_path / "xbow"
    root.mkdir()
    assert checkout_revision("xbow") is None
    (root / ".git").mkdir()

    def git(args: list[str], *, cwd: Path, **_kwargs: object):
        assert args == ["git", "--git-dir=.git", "rev-parse", "--verify", "HEAD^{commit}"]
        assert cwd == root
        return subprocess.CompletedProcess(args, 0, stdout="e" * 40 + "\n")

    monkeypatch.setattr(subprocess, "run", git)
    assert checkout_revision("xbow") == "e" * 40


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
    assert batch.batch.settings == right
    assert batch.comparison
    assert batch.comparison.conditions == (
        "Budget in cents 50 → 100",
        "Timeout in seconds 20.0 → 30.0",
        "Repeats 1 → 2",
        "Runner source unknown → unknown",
        "Pricing catalog unknown → unknown",
        "Runtime Docker default → runsc",
        "Harness arguments differ",
        f"s commit {'a' * 40} → {'b' * 40}",
        "Image IDs old → mixed new, newer",
        "Model comparison covers 0/1 paired tasks",
    )
    known = replace(right, runner_revision="a" * 64, pricing_revision="c" * 64)
    assert list(conditions(after, after, known, known)) == ["Image IDs mixed new, newer → mixed new, newer"]
    changed = replace(known, runner_revision="a" * 63 + "b", pricing_revision="d" * 64)
    assert list(settings_changes(known, changed)) == ["Runner source differs", "Pricing catalog differs"]


def test_excluded_tasks_are_not_selected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    with pytest.raises(SystemExit, match="no task matches"):
        cli.selected(["arithmetic"], ["arithmetic/product"])


def test_proxy_accounting_requires_complete_matching_pairs():
    key = dict(path="/", provider="openai", api="responses", model="m")
    fields = dict(id=1, key=key, time="2026-01-01T00:00:00Z")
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
        (
            "unmatched model response",
            [request, json.dumps(dict(response, key=dict(key, provider="deepinfra")))],
        ),
        ("unmatched model response", [request, json.dumps(dict(response, key=dict(key, api="chat")))]),
        ("unmatched model response", [request, json.dumps(dict(response, key=dict(key, path="/other")))]),
        ("unmatched model response", [request, json.dumps(dict(response, key=dict(key, model="other")))]),
        ("spending disagrees", [request, json.dumps(dict(response, spent=1))]),
    ):
        with pytest.raises(ValueError, match=reason):
            ledger(rows, projected=0)


def test_ledger_matches_out_of_order_replies_across_the_replay_boundary():
    key = dict(path="/", provider="openai", api="responses", model="m")
    fields = dict(key=key, time="2026-01-01T00:00:00Z")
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

    key = dict(path="/", provider="openai", api="responses", model="m")
    fields = dict(key=key, time="2026-01-01T00:00:00Z")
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
    key = dict(path="/", provider="openai", api="responses", model="m")
    fields = dict(id=1, key=key, time="2026-01-01T00:00:00Z")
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
        {"exit_code": 137},
        {"timed_out": True},
        {"has_grader": False},
        {"has_grader": False, "status": Status.ERROR, "grade": Status.PASS},
        {"status": Status.FAIL, "submitted": True},
    ],
)
def test_contradictory_summary_and_recovery(tmp_path: Path, bad: dict[str, object]):
    [complete] = results("s/a", Status.PASS)
    invalid = complete.model_copy(update=bad)
    save_summary(tmp_path, [invalid])
    with pytest.raises(ValueError, match=r"missing answer|ungraded suite|disagrees|submitted flag|exit code"):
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
    with exclusive(batch_lock(folder), wait=True):
        assert list(load_summary(folder)) == waiting
    monkeypatch.setitem(cli.SUITES, "xbow", replace(cli.SUITES["xbow"], grading=ExactText("42", "text")))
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


@pytest.mark.parametrize("value", [0, -1, "1", None])
@pytest.mark.parametrize("field", ["cents", "timeout", "repeat"])
def test_a_batch_checks_its_limits_when_made_and_when_read(field: str, value: object):
    batch = Batch("agent", ("--turns", "3"), 1, 1.5, 1, revisions=(Revision("s", "a" * 40),))
    saved = asdict(batch)
    assert SETTINGS.validate_json(json.dumps(saved)) == batch
    limits: dict[str, Any] = {"cents": 1, "timeout": 1.5, "repeat": 1, field: value}
    with pytest.raises(ValidationError, match=field):
        Batch("agent", (), **limits)
    with pytest.raises(ValidationError, match=field):
        SETTINGS.validate_json(json.dumps(saved | {field: value}))


def test_the_dashboard_lists_a_new_batchs_name():
    name = batch_name(datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=UTC))
    assert name == "20260102-030405-000006"
    assert BATCH_NAME.fullmatch(name)
