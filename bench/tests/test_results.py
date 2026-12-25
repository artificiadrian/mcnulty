import json
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from saved import changed, results, saved
from tasks import installation, task

from bench.analysis.conditions import conditions, settings_changes
from bench.analysis.scores import Exclusions, scores
from bench.analysis.text import describe_difference, describe_scores, points
from bench.cli import run_command
from bench.dashboard.library import Library
from bench.locks import batch_lock, exclusive
from bench.saved.attempts import (
    Crashed,
    TimedOut,
    Unfinished,
    ending_of,
    result_json,
    save_result,
    verdict_of,
)
from bench.saved.batches import (
    BATCH_NAME,
    SETTINGS,
    Batch,
    Revision,
    batch_name,
    plan_attempt,
    read_settings,
    save_summary,
    snapshot,
    write_json,
)
from bench.verdicts import Passed, Status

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


@pytest.mark.parametrize("field", ["submitted", "answer_present", "timed_out"])
@pytest.mark.parametrize("value", ["false", "yes", 0, 1])
def test_verdict_booleans_are_strict(field: str, value: object):
    [passed] = results("s/a", Status.PASS)
    with pytest.raises(ValueError, match=field):
        _ = changed(passed, **{field: value})


def test_valid_timeouts_and_failed_harnesses_keep_their_grades():
    [passed] = results("s/a", Status.PASS)
    timeout = changed(passed, timed_out=True, exit_code=None)
    failure = changed(passed, status=Status.ERROR, exit_code=137)
    assert (timeout.status, ending_of(timeout)) == (Status.PASS, TimedOut())
    assert (failure.status, ending_of(failure), verdict_of(failure)) == (Status.ERROR, Crashed(137), Passed())


def test_recovery_preserves_the_pinned_image(tmp_path: Path):
    planned = Unfinished(plan_attempt(task("xbow", "a"), 1, image="original"))
    save_summary(tmp_path, [planned])
    path = tmp_path / planned.planned.id / "result.json"
    path.parent.mkdir(parents=True)
    [other] = results("xbow/a", Status.PASS)
    write_json(path, result_json(other) | {"image": "different"})
    assert snapshot(tmp_path).rows == (planned,)
    write_json(path, result_json(other) | {"image": "original"})
    assert snapshot(tmp_path).rows[0].status == Status.PASS


def test_recovery_requires_matching_grader_policy(tmp_path: Path):
    planned = Unfinished(plan_attempt(task("xbow", "a"), 1))
    save_summary(tmp_path, [planned])
    path = tmp_path / planned.planned.id / "result.json"
    path.parent.mkdir(parents=True)
    [other] = results("xbow/a", Status.ERROR, has_grader=False)
    write_json(path, result_json(other))
    assert snapshot(tmp_path).rows == (planned,)
    with pytest.raises(ValueError, match="has_grader"):
        _ = changed(planned, has_grader="false")


def test_compare_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    for name, batch in (("before", BEFORE), ("after", AFTER)):
        (tmp_path / name).mkdir()
        save_summary(tmp_path / name, batch)
    assert [run.status for run in snapshot(tmp_path / "before").rows] == [run.status for run in BEFORE]
    argv = ["compare", str(tmp_path / "before"), str(tmp_path / "after")]
    assert run_command(argv, installation(tmp_path)) == 0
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
        _ = snapshot(folder).rows
    assert Library(tmp_path).batch(folder.name, None) is None


def test_same_image_tag_can_cover_different_builds(tmp_path: Path):
    left = Batch("agent", (), 50, 20, 1, runtime="", revisions=(Revision("s", "a" * 40),))
    right = Batch("agent", ("private",), 100, 30, 2, runtime="runsc", revisions=(Revision("s", "b" * 40),))
    for name, batch, ids in (("before", left, ["old"]), ("after", right, ["new", "newer"])):
        folder = tmp_path / name
        folder.mkdir()
        write_json(folder / "batch.json", asdict(batch))
        rows = results("s/a", *([Status.PASS] * len(ids)))
        save_summary(folder, [changed(row, image=image) for row, image in zip(rows, ids, strict=True)])
    before, after = snapshot(tmp_path / "before"), snapshot(tmp_path / "after")
    batch = Library(tmp_path).describe(after, before)
    assert batch.batch.settings == right
    assert batch.comparison
    assert batch.comparison.conditions == (
        "Budget in cents 50 → 100",
        "Timeout in seconds 20.0 → 30.0",
        "Repeats 1 → 2",
        "Runner source unknown → unknown",
        "Provider prices unknown → unknown",
        "Runtime Docker default → runsc",
        "Harness arguments differ",
        f"s commit {'a' * 40} → {'b' * 40}",
        "Image IDs old → mixed new, newer",
        "Model comparison covers 0/1 paired tasks",
    )
    known = replace(right, runner_revision="a" * 64, pricing_revision="c" * 64)
    assert list(conditions(after, after, known, known)) == ["Image IDs mixed new, newer → mixed new, newer"]
    different = replace(known, runner_revision="a" * 63 + "b", pricing_revision="d" * 64)
    assert list(settings_changes(known, different)) == ["Runner source differs", "Provider prices differs"]


def test_stopped_batch_recovery(tmp_path: Path):
    from bench.dashboard.library import Library
    from bench.saved.batches import write_json

    folder = tmp_path / "20261218-121212-000000"
    waiting = results("xbow/a", Status.INCOMPLETE, Status.INCOMPLETE, Status.INCOMPLETE)
    path = folder / "xbow/a/1/result.json"
    path.parent.mkdir(parents=True)
    save_summary(folder, waiting)
    summary = (folder / "summary.json").read_bytes()
    [done] = results("xbow/a", Status.PASS)
    write_json(path, result_json(done))
    wrong = folder / "xbow/a/2"
    wrong.mkdir()
    write_json(wrong / "result.json", result_json(done))
    with exclusive(batch_lock(folder), wait=True):
        assert list(snapshot(folder).rows) == waiting
    assert list(snapshot(folder).rows) == [done, *waiting[1:]]
    batch = Library(tmp_path).batch(folder.name, None)
    assert batch
    assert [row.status for row in batch.runs] == ["pass", "incomplete", "incomplete"]
    assert all(row.has_flag for row in batch.runs)
    assert (folder / "summary.json").read_bytes() == summary
    path.unlink()
    path.symlink_to(wrong / "result.json")
    assert list(snapshot(folder).rows) == waiting


@pytest.mark.parametrize("task", ["../a", "s/../a", "/bad", "a//b", "s/a/b/c"])
def test_invalid_saved_path(task: str):
    with pytest.raises(ValueError, match="task"):
        _ = results(task, Status.PASS)


@pytest.mark.parametrize("value", [0, -1, "1", None])
@pytest.mark.parametrize("field", ["cents", "timeout", "repeat"])
def test_a_batch_checks_its_limits_when_made_and_when_read(field: str, value: object):
    batch = Batch("agent", ("--turns", "3"), 1, 1.5, 1, revisions=(Revision("s", "a" * 40),))
    saved = asdict(batch)
    assert SETTINGS.validate_json(json.dumps(saved)) == batch
    limits: dict[str, Any] = {"cents": 1, "timeout": 1.5, "repeat": 1, field: value}
    with pytest.raises(ValidationError, match=field):
        _ = Batch("agent", (), **limits)
    with pytest.raises(ValidationError, match=field):
        _ = SETTINGS.validate_json(json.dumps(saved | {field: value}))


def test_the_dashboard_lists_a_new_batchs_name():
    name = batch_name(datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=UTC))
    assert name == "20260102-030405-000006"
    assert BATCH_NAME.fullmatch(name)


@pytest.mark.parametrize(
    ("bad", "problem"),
    [
        *(
            ({field: value}, field)
            for field, values in {
                "exit_code": (False, "0", 0.0, -1, 256),
                "seconds": (False, "0", -1, float("inf"), float("nan")),
                "usd": (False, "0", -1, 1e300, float("inf"), float("nan")),
                "attempt": (2**53,),
            }.items()
            for value in values
        ),
        ({"answer_present": False, "submitted": True}, "contradict"),
        ({"grade": Status.FAIL}, "contradict"),
        ({"exit_code": 137}, "reached an end"),
        ({"timed_out": True}, "contradict"),
        ({"has_grader": False}, "ungraded suite"),
        ({"has_grader": False, "status": Status.ERROR, "grade": Status.PASS}, "ungraded suite"),
        ({"status": Status.FAIL, "submitted": True}, "contradict"),
    ],
)
def test_an_impossible_result_never_enters_a_summary(tmp_path: Path, bad: dict[str, object], problem: str):
    [complete] = results("s/a", Status.PASS)
    invalid = result_json(complete) | bad
    write_json(tmp_path / "summary.json", [invalid])
    with pytest.raises(ValueError, match=problem):
        _ = snapshot(tmp_path).rows
    waiting = results("s/a", Status.INCOMPLETE)
    save_summary(tmp_path, waiting)
    folder = tmp_path / "s/a/1"
    folder.mkdir(parents=True)
    write_json(folder / "result.json", invalid)
    assert list(snapshot(tmp_path).rows) == waiting


@pytest.mark.parametrize(("exit_code", "usd"), [(None, None), (0, 0), (255, 0.125)])
def test_saved_zero_and_unknown(tmp_path: Path, exit_code: int | None, usd: float | None):
    save_summary(tmp_path, [saved("s/a", Status.ERROR, exit_code=exit_code, usd=usd, seconds=0)])
    [row] = map(save_result, snapshot(tmp_path).rows)
    assert (row.exit_code, row.usd, row.seconds) == (exit_code, usd, 0)


@pytest.mark.parametrize(
    "bad",
    [
        {"timeout": True},
        {"timeout": "1"},
        {"cents": 10**400},
        {"repeat": 2**53},
        {"runner_revision": "x" * 64},
        {"pricing_revision": "x" * 64},
    ],
)
def test_unusable_settings_are_unknown(tmp_path: Path, bad: dict[str, object]):
    settings: dict[str, object] = dict(image="agent", args=[], cents=1, timeout=1, repeat=1)
    write_json(tmp_path / "batch.json", settings)
    batch = read_settings(tmp_path)
    assert batch
    assert (batch.runner_revision, batch.pricing_revision) == (None, None)
    write_json(tmp_path / "batch.json", settings | bad)
    assert read_settings(tmp_path) is None


@pytest.mark.parametrize("missing", ["cents", "timeout", "repeat"])
def test_a_saved_batch_never_takes_a_default_limit(tmp_path: Path, missing: str):
    settings: dict[str, object] = dict(image="agent", args=[], cents=1, timeout=1, repeat=1)
    del settings[missing]
    write_json(tmp_path / "batch.json", settings)
    assert read_settings(tmp_path) is None
