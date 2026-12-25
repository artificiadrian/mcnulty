from dataclasses import asdict
from pathlib import Path

import pytest
from saved import changed, results, saved
from tasks import task

from bench.analysis.delivery import (
    Answers,
    Limits,
    Spending,
    SubmissionCount,
    delivery,
    outcomes,
    over_budget,
    spending,
)
from bench.analysis.scores import scores
from bench.analysis.text import describe_comparison, describe_outcomes
from bench.contract import Answer
from bench.dashboard.library import Library
from bench.saved.attempts import Charges, Result, Unfinished, charges_of
from bench.saved.batches import Batch, Snapshot, plan_attempt, save_summary, snapshot, write_json
from bench.verdicts import Status


def run(
    attempt: int,
    status: Status,
    usd: float | None,
    *,
    task: str = "sample/a",
    submitted: bool | None = None,
    present: bool | None = None,
    timeout: bool = False,
):
    return saved(
        task, status, attempt, usd=usd, submitted=submitted, timed_out=timeout,
        **{} if present is None else {"answer_present": present},
    )  # fmt: skip


def compare(root: Path, left: list[Result], right: list[Result], repeat: int):
    for name, rows in (("before", left), ("after", right)):
        folder = root / name
        folder.mkdir()
        save_summary(folder, rows)
        write_json(folder / "batch.json", asdict(Batch("agent", (), 100, 30, repeat)))
    data = Library(root).describe(snapshot(root / "after"), snapshot(root / "before"))
    assert data.comparison
    return data.comparison


def test_nanodollar_sum_can_exceed_float_range():
    rows = [run(i, Status.PASS, 1e299) for i in (1, 2)]
    assert spending(rows).usd == 2e299


def test_lost_replies_leave_the_limit_open_only_when_they_decide_it():
    settings = Batch("agent", (), 100, 30, 1)
    row = run(1, Status.PASS, 1.2)
    assert over_budget(charges_of(row), settings) is True
    assert over_budget(Charges(1.2, 0.1), settings) is True
    assert over_budget(Charges(1.2, 0.3), settings) is None
    assert spending([changed(row, lost_usd=0.3)]).lost_usd == 0.3


def test_excluded_spend_can_reverse_a_cost_gain(tmp_path: Path):
    before = [run(i, Status.PASS if i % 2 else Status.FAIL, 1) for i in range(1, 5)]
    after = [run(i, Status.PASS if i % 2 else Status.ERROR, 0.5 if i % 2 else 4) for i in range(1, 5)]
    after.append(run(1, Status.ERROR, 100, task="sample/added"))
    comparison = compare(tmp_path, before, after, 4)
    [pair] = comparison.suites
    assert pair.score.error is None
    assert pair.score.change == 0.5
    assert pair.cost
    assert (pair.cost.before.value, pair.cost.after.value) == (1, 0.5)
    [item] = comparison.delivery
    assert item.planned
    assert item.shared == 1
    assert item.before.solved == item.after.solved == 2
    assert (item.before.scored, item.after.scored) == (4, 2)
    assert item.before.spending == Spending(usd=4, lost_usd=0, unknown=0, runs=4)
    assert item.after.spending == Spending(usd=9, lost_usd=0, unknown=0, runs=4)
    assert item.bounds
    assert item.bounds.low == 0
    assert any(
        "Batch 2/4 solved, 2 scored, 2 errors" in line and "$9.0000 known" in line
        for line in describe_comparison(comparison)
    )


def test_submissions_and_passes_within_limits_can_fall_as_score_rises(tmp_path: Path):
    before: list[Result] = []
    after: list[Result] = []
    for name in ("sample/a", "sample/b", "sample/c", "sample/d"):
        before.extend(
            run(i, Status.PASS if i <= 2 else Status.FAIL, 0.9, task=name, submitted=i <= 2)
            for i in range(1, 5)
        )
        after.extend(
            (
                run(1, Status.PASS, 1.50, task=name, submitted=True),
                run(2, Status.PASS, 0.55, task=name, submitted=False, present=False, timeout=True),
                run(3, Status.PASS, 0.50, task=name, submitted=False, present=True),
                run(4, Status.FAIL, 0.25, task=name, submitted=False),
            )
        )
    comparison = compare(tmp_path, before, after, 4)
    [pair] = comparison.suites
    assert pair.score.change == 0.25
    assert pair.score.error == 0
    [item] = comparison.delivery
    assert item.before.limits == Limits(
        over=0, solved=8, submitted=SubmissionCount(correct=8, assessed=8), unresolved=0
    )
    assert item.after.timeouts == 4
    assert item.after.limits == Limits(
        over=4, solved=4, submitted=SubmissionCount(correct=0, assessed=4), unresolved=0
    )
    assert item.after.answers == Answers(submitted=4, missing=4, incorrect=4, unknown=0)
    assert any("4 solved within limits, 0 also submitted" in line for line in describe_comparison(comparison))


def test_over_budget_requires_a_known_excess_charge():
    settings = Batch("agent", (), 100, 30, 1)
    at_limit = run(1, Status.PASS, 1)
    assert over_budget(charges_of(at_limit), settings) is False
    assert over_budget(charges_of(at_limit), None) is None
    assert over_budget(None, settings) is None
    assert over_budget(Charges(1.000000001), settings) is True


def test_only_verdicts_on_solves_within_limits_count():
    settings = Batch("agent", (), 100, 30, 2)

    def pair(cost: int):
        return outcomes(
            [run(1, Status.PASS, cost), run(2, Status.PASS, 3 - cost, submitted=False, present=True)],
            settings,
        )

    unknown, wrong = pair(1), pair(2)
    assert unknown.answers == wrong.answers
    assert unknown.limits
    assert wrong.limits
    assert unknown.limits.submitted == SubmissionCount(correct=0, assessed=0)
    assert wrong.limits.submitted == SubmissionCount(correct=0, assessed=1)
    assert any("— also submitted (0/1 assessed)" in line for line in describe_outcomes("Batch", unknown))


def test_negative_verdict_counts_even_without_an_answer_file_check():
    rows = [run(i, Status.PASS, 1, submitted=value) for i, value in enumerate((True, False, None), 1)]
    item = outcomes(rows, Batch("agent", (), 100, 30, 3))
    assert item.limits
    assert item.limits.submitted == SubmissionCount(correct=1, assessed=2)
    assert any("1 also submitted (2/3 assessed)" in line for line in describe_outcomes("Batch", item))


def test_unknown_evidence_is_never_confirmed():
    rows = [
        run(1, Status.PASS, None, submitted=True),
        changed(run(2, Status.PASS, 1.2), lost_usd=0.4),
        run(3, Status.PASS, 1),
        run(4, Status.ERROR, 0),
        run(5, Status.CANCELLED, None),
        run(6, Status.INCOMPLETE, None),
    ]
    item = outcomes(rows, Batch("agent", (), 100, 30, 6))
    assert item.spending == Spending(usd=2.2, lost_usd=0.4, unknown=3, runs=6)
    assert item.limits == Limits(
        over=0, solved=1, submitted=SubmissionCount(correct=0, assessed=0), unresolved=2
    )
    assert item.answers == Answers(submitted=1, missing=0, incorrect=0, unknown=2)
    assert (item.errors, item.cancelled, item.unfinished) == (1, 1, 1)
    assert outcomes(rows, None).limits is None
    plain = outcomes([changed(rows[2], answer=Answer.TEXT)], Batch("agent", (), 100, 30, 1))
    assert plain.answers is None
    assert plain.limits
    assert plain.limits.submitted is None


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
    excluded = changed(failed, grade=Status.PASS)
    batch = Snapshot(tmp_path, (excluded,), live=False)
    [change] = delivery(batch, batch, config, config)
    assert change.bounds
    assert (change.bounds.low, change.bounds.high) == (-1, 1)


def test_delivery_skips_live_and_ungraded_and_omits_bounds_without_gaps(tmp_path: Path):
    config = Batch("agent", (), 1, 1, 1)
    ungraded = Unfinished(plan_attempt(task("nua", "b"), 1))
    assert ungraded.planned.has_grader is False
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
    gap = Unfinished(plan_attempt(task("xbow", "a"), 1))
    assert gap.planned.has_grader is True
    baseline = Snapshot(tmp_path, (gap,), live=False)
    for row, settings in (
        (gap, None),
        (gap, Batch("agent", (), 1, 1, 2)),
        (changed(gap, attempt=2), config),
        (changed(gap, answer=Answer.TEXT), config),
        (changed(gap, status=Status.ERROR, grade=Status.UNGRADED), config),
        (changed(gap, has_grader=False), config),
    ):
        batch = Snapshot(tmp_path, (row,), live=False)
        [change] = delivery(baseline, batch, config, settings)
        assert change.before.gaps == change.after.gaps == 1
        assert not change.planned
        assert change.bounds is None
