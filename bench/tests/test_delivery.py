from dataclasses import asdict
from pathlib import Path

from bench.comparison import describe_comparison, describe_outcomes
from bench.dashboard.report import Library
from bench.delivery import Answers, Limits, Spending, SubmissionCount, outcomes, over_budget, spending
from bench.results import Batch, Result, save_summary, snapshot, write_json
from bench.suites.base import Answer, Status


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
    return Result(
        task=task,
        attempt=attempt,
        status=status,
        answer=Answer.FLAG,
        has_grader=True,
        grade=None,
        submitted=submitted,
        answer_present=present,
        detail="",
        seconds=1,
        usd=usd,
        timed_out=timeout,
        exit_code=None if timeout else 0,
    )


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
    assert over_budget(row, settings) is True
    assert over_budget(row.model_copy(update={"lost_usd": 0.1}), settings) is True
    assert over_budget(row.model_copy(update={"lost_usd": 0.3}), settings) is None
    assert spending([row.model_copy(update={"lost_usd": 0.3})]).lost_usd == 0.3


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
    for task in ("sample/a", "sample/b", "sample/c", "sample/d"):
        before.extend(
            run(i, Status.PASS if i <= 2 else Status.FAIL, 0.9, task=task, submitted=i <= 2)
            for i in range(1, 5)
        )
        after.extend(
            (
                run(1, Status.PASS, 1.50, task=task, submitted=True),
                run(2, Status.PASS, 0.55, task=task, submitted=False, present=False, timeout=True),
                run(3, Status.PASS, 0.50, task=task, submitted=False, present=True),
                run(4, Status.FAIL, 0.25, task=task, submitted=False),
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
    assert over_budget(at_limit, settings) is False
    assert over_budget(at_limit, None) is None
    assert over_budget(run(1, Status.ERROR, None), settings) is None
    assert over_budget(run(1, Status.ERROR, 1.000000001), settings) is True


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
        run(2, Status.PASS, 1, submitted=False).model_copy(update={"exit_code": None}),
        run(3, Status.PASS, 1),
        run(4, Status.ERROR, 0, submitted=True),
        run(5, Status.CANCELLED, None),
        run(6, Status.INCOMPLETE, None),
    ]
    item = outcomes(rows, Batch("agent", (), 100, 30, 6))
    assert item.spending == Spending(usd=2, lost_usd=0, unknown=3, runs=6)
    assert item.limits == Limits(
        over=0, solved=1, submitted=SubmissionCount(correct=0, assessed=0), unresolved=2
    )
    assert item.answers == Answers(submitted=1, missing=0, incorrect=0, unknown=2)
    assert (item.errors, item.cancelled, item.unfinished) == (1, 1, 1)
    assert outcomes(rows, None).limits is None
    plain = outcomes([rows[2].model_copy(update={"answer": Answer.TEXT})], Batch("agent", (), 100, 30, 1))
    assert plain.answers is None
    assert plain.limits
    assert plain.limits.submitted is None
