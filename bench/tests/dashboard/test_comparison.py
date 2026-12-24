import json
from contextlib import ExitStack
from pathlib import Path

import pytest
from timelines import BATCH, EVENTS, OLDER, asked, event, finished, replied, result

from bench.comparison import Attempt, Average, Pair, Submissions, SuiteChange, describe_comparison
from bench.dashboard import report
from bench.dashboard.report import Library
from bench.locks import batch_lock, exclusive
from bench.results import Difference, attempt_folder, describe_difference, describe_scores, save_summary
from bench.suites.base import Status


def test_batch_facts_and_comparison(library: Library):
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    first, second = batch.runs
    facts = first.facts
    assert (facts.turns, facts.requests, facts.server_errors, facts.spent) == (2, 3, 1, 1)
    assert second.status == "incomplete"
    assert batch.comparison is not None
    cost = Pair(shared=1, before=Average(value=1, solved=0, runs=1), after=Average(value=1, solved=1, runs=1))
    turns = Pair(
        shared=1, before=Average(value=2, solved=0, runs=1), after=Average(value=2, solved=1, runs=1)
    )
    assert batch.comparison.suites == (
        SuiteChange(
            score=Difference(
                suite="xbow", before=0, after=1, error=None, shared=1, before_runs=1, after_runs=1
            ),
            cost=cost,
            turns=turns,
            submissions=Submissions(sample=None, before_unknown=1, after_unknown=1),
        ),
    )
    assert batch.comparison.cost == cost
    assert batch.comparison.turns == turns


def test_changed_tasks_link_actual_baseline_attempts(library: Library):
    same = result("xbow/b", Status.FAIL)
    save_summary(
        library.root / OLDER,
        [result("xbow/a", Status.FAIL), result("xbow/a", Status.ERROR, 3), same],
    )
    save_summary(library.root / BATCH, [result("xbow/a", Status.PASS), same, result("xbow/c", Status.FAIL)])
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    assert batch.comparison.baseline == {
        "xbow/a": (Attempt(attempt=1, status=Status.FAIL), Attempt(attempt=3, status=Status.ERROR))
    }


def test_gap_range_uses_planned_tasks_without_changing_paired_score(library: Library):
    for folder, outcomes in [(OLDER, "PPF"), (BATCH, "PEE")]:
        rows = [
            result("xbow/a", {"P": Status.PASS, "E": Status.ERROR, "F": Status.FAIL}[code], index).model_copy(
                update={"has_grader": True}
            )
            for index, code in enumerate(outcomes, 1)
        ]
        save_summary(library.root / folder, rows)
        settings: dict[str, object] = {"image": "test", "args": [], "cents": 10, "timeout": 1, "repeat": 3}
        _ = (library.root / folder / "batch.json").write_text(json.dumps(settings), encoding="utf-8")
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    [gap] = batch.comparison.delivery
    assert gap.bounds
    assert gap.bounds.low == pytest.approx(-1 / 3)
    assert batch.comparison.suites[0].score.change == pytest.approx(1 / 3)
    assert any(
        "0/3 → 2/3, possible change -33.3 to +33.3 points" in line
        for line in describe_comparison(batch.comparison)
    )


@pytest.mark.parametrize(("live", "label"), [(OLDER, "Baseline"), (BATCH, "Batch"), (None, "Both batches")])
def test_running_comparison(library: Library, live: str | None, label: str):
    with ExitStack() as stack:
        for folder in (BATCH, OLDER):
            if live is None or folder == live:
                stack.enter_context(exclusive(batch_lock(library.root / folder), wait=False))
        batch = library.batch(BATCH, OLDER)
        assert batch
        assert batch.comparison
        assert not batch.comparison.delivery
        assert next(describe_comparison(batch.comparison)) == f"Provisional comparison · {label} running"
    final = library.batch(BATCH, OLDER)
    assert final
    assert final.comparison
    assert final.comparison.running is None


def test_baseline_reads_only_graded_attempts_with_current_usage(
    library: Library, monkeypatch: pytest.MonkeyPatch
):
    folder = library.root / OLDER
    saved = [
        result("xbow/a", Status.PASS, usd=1),
        result("xbow/a", Status.ERROR, 2, usd=1),
        result("xbow/b", Status.FAIL, usd=1),
        result("xbow/a", Status.FAIL, 3),
    ]
    save_summary(folder, saved)
    skipped: set[Path] = set()
    for row in saved[1:]:
        run = attempt_folder(folder, row)
        run.mkdir(parents=True)
        _ = (run / "events.jsonl").write_text("invalid\ninvalid\n", encoding="utf-8")
        skipped.add(run)
    read = report.read_story

    def checked(folder: Path, *, live: bool):
        assert folder not in skipped
        return read(folder, live=live)

    monkeypatch.setattr(report, "read_story", checked)
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert batch.comparison.turns is not None
    assert batch.comparison.turns.shared == 1


def test_known_zero_and_unknown_charge_have_the_same_rules_on_both_sides(library: Library):
    for folder in (BATCH, OLDER):
        save_summary(library.root / folder, [result("xbow/a", Status.PASS, usd=0)])
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert batch.comparison.turns is not None
    assert batch.comparison.turns.before == batch.comparison.turns.after == Average(value=2, solved=1, runs=1)
    assert batch.comparison.cost
    assert batch.comparison.cost.after.value == 0
    save_summary(library.root / BATCH, [result("xbow/a", Status.PASS)])
    unknown = library.batch(BATCH, OLDER)
    assert unknown is not None
    assert unknown.comparison is not None
    assert unknown.comparison.turns is None
    assert unknown.comparison.cost is None
    assert not unknown.cost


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
    [score] = batch.batch.scores
    [change] = batch.comparison.suites
    assert (score.solved, score.error, score.tasks, score.scored) == (0.25, 0.25, 3, 2)
    assert (change.score.change, change.score.error, change.score.shared) == (-0.25, 0.25, 2)
    assert describe_scores(after) == [
        "xbow: 25.0 ± 25.0% solved (SE across tasks), 2 tasks, 3 runs, 2 runs not scored"
    ]
    assert (
        describe_difference(change.score)
        == "xbow: 50.0% → 25.0%, -25.0 ± 25.0 points over 2 shared scored tasks (SE across tasks)"
    )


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
        _ = (run / "events.jsonl").write_text("\n".join(item.model_dump_json() for item in events))
    save_summary(library.root / BATCH, results)
    batch = library.batch(BATCH, None)
    assert batch is not None
    assert batch.cost["xbow"].value == 3.5


def test_usage_counts_only_shared_tasks_with_timelines(library: Library):
    for name in (BATCH, OLDER):
        save_summary(
            library.root / name, [result("xbow/a", Status.PASS, usd=1), result("xbow/b", Status.FAIL, usd=2)]
        )
    batch = library.batch(BATCH, OLDER)
    assert batch is not None
    assert batch.comparison is not None
    assert batch.comparison.turns is not None
    assert (batch.comparison.suites[0].score.shared, batch.comparison.turns.shared) == (2, 1)


def test_small_charges_remain_visible_in_both_directions(library: Library):
    for folder, usd in ((OLDER, 0), (BATCH, 0.00001345)):
        save_summary(library.root / folder, [result("xbow/a", Status.PASS, usd=usd)])
    for name, old, label in ((BATCH, OLDER, "$0.0000 → <$0.0001"), (OLDER, BATCH, "<$0.0001 → $0.0000")):
        batch = library.batch(name, old)
        assert batch
        assert batch.comparison
        assert any(label in line for line in describe_comparison(batch.comparison))


def test_comparison_names_models_seen_in_the_usage_sample(library: Library):
    path = library.root / OLDER / "xbow/a/1/events.jsonl"
    baseline = event(2, "asked", turn=1, provider="deepinfra", model="other")
    lines = (e.model_dump_json() for e in [EVENTS[0], baseline, replied(3), finished(Status.FAIL)])
    _ = path.write_text("\n".join(lines), encoding="utf-8")
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    assert "Observed models on paired tasks deepinfra/other → openai/sample" in batch.comparison.conditions


def test_mixed_models_survive_equal_aggregate_sets(library: Library):
    for folder, labels in ((BATCH, ("first", "second", None)), (OLDER, ("second", "first", None))):
        rows = [result(f"xbow/{i}", Status.PASS, usd=1) for i in range(3)]
        save_summary(library.root / folder, rows)
        for row, name in zip(rows, labels, strict=True):
            path = library.root / folder / row.task / "1"
            path.mkdir(parents=True)
            sent = event(2, "asked", turn=1, provider="openai", model=name) if name else asked(2)
            lines = (e.model_dump_json() for e in [EVENTS[0], sent, replied(3), finished(Status.PASS)])
            _ = (path / "events.jsonl").write_text("\n".join(lines), encoding="utf-8")
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    names = "mixed openai/first, openai/second, unknown"
    assert f"Observed models on paired tasks {names} → {names}" in batch.comparison.conditions


def test_partial_repeat_still_identifies_its_model(library: Library):
    first = result("xbow/a", Status.PASS, usd=1)
    partial = result("xbow/a", Status.FAIL, 2, usd=1).model_copy(update={"coverage": ("gap",)})
    save_summary(library.root / BATCH, [first, partial])
    path = attempt_folder(library.root / BATCH, partial)
    path.mkdir()
    other = event(2, "asked", turn=1, provider="openai", model="variant")
    _ = (path / "events.jsonl").write_text(other.model_dump_json(), encoding="utf-8")
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    assert "Model comparison covers 1/1 paired tasks, 1/1 → 1/2 scored runs" in batch.comparison.conditions
    assert any("openai/variant" in note for note in batch.comparison.conditions)


def test_missing_timeline_shrinks_one_usage_sample(library: Library):
    rows = [result("xbow/a", Status.PASS, usd=1), result("xbow/a", Status.PASS, 2, usd=9)]
    for folder in (BATCH, OLDER):
        save_summary(library.root / folder, rows)
    second = library.root / OLDER / "xbow/a/2"
    second.mkdir()
    _ = (second / "events.jsonl").write_bytes((second.parent / "1/events.jsonl").read_bytes())
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    assert "Model comparison covers 1/1 paired tasks, 2/2 → 1/2 scored runs" in batch.comparison.conditions
    [change] = batch.comparison.suites
    assert change.score.before == change.score.after == 1
    assert change.score.before_runs == change.score.after_runs == 2
    assert change.cost is not None
    assert change.cost.before == change.cost.after == Average(value=5, solved=1, runs=2)
    assert change.turns is not None
    assert (change.turns.before.runs, change.turns.after.runs) == (2, 1)
    assert [row.usd for row in batch.runs] == [1, 9]
    lines = list(describe_comparison(batch.comparison))
    assert any("Cost $5.0000 → $5.0000" in line and "2/2 → 2/2" in line for line in lines)
    assert any("Turns" in line and "2/2 → 1/2" in line for line in lines)


def test_priced_sample_keeps_its_own_score_and_excluded_spend(library: Library):
    rows = [result("xbow/a", Status.PASS, usd=1), result("xbow/a", Status.FAIL, 2, usd=9)]
    save_summary(library.root / OLDER, rows)
    save_summary(
        library.root / BATCH,
        [
            rows[0],
            result("xbow/a", Status.FAIL, 2),
            result("xbow/a", Status.ERROR, 3, usd=4),
            result("xbow/a", Status.ERROR, 4),
            result("xbow/b", Status.CANCELLED, usd=0),
        ],
    )
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    [change] = batch.comparison.suites
    assert change.score.before == change.score.after == 0.5
    assert change.cost
    assert change.cost.after == Average(value=1, solved=1, runs=1)
    assert change.cost.before == Average(value=5, solved=0.5, runs=2)
    cancelled, errors = batch.comparison.spending
    assert (cancelled.status, cancelled.after.usd, cancelled.after.unknown) == (Status.CANCELLED, 0, 0)
    assert (errors.status, errors.after.usd, errors.after.unknown) == (Status.ERROR, 4, 1)
    assert (errors.before.runs, errors.after.runs) == (0, 2)


def test_correct_answers_can_fall_while_pass_rate_rises(library: Library):
    def answer(status: Status, attempt: int, correct: bool, *, present: bool = True):
        return result("xbow/a", status, attempt).model_copy(
            update={"submitted": correct, "answer_present": present}
        )

    other = result("other/a", Status.PASS)
    save_summary(
        library.root / OLDER,
        [answer(Status.PASS, 1, True), answer(Status.FAIL, 2, False), result("xbow/b", Status.FAIL), other],
    )
    save_summary(
        library.root / BATCH,
        [
            answer(Status.PASS, 1, False, present=False),
            answer(Status.PASS, 2, False),
            answer(Status.ERROR, 3, True).model_copy(update={"grade": Status.PASS}),
            result("xbow/b", Status.PASS).model_copy(update={"submitted": True}),
            result("xbow/c", Status.PASS),
            other,
        ],
    )
    batch = library.batch(BATCH, OLDER)
    assert batch
    assert batch.comparison
    nonflag, flag = batch.comparison.suites
    assert nonflag.submissions is None
    assert flag.submissions
    assert flag.submissions.sample
    assert (flag.submissions.before_unknown, flag.submissions.after_unknown) == (1, 0)
    assert flag.submissions.sample.before == Average(value=0.5, solved=0.5, runs=2)
    assert flag.submissions.sample.after == Average(value=0, solved=1, runs=2)
    lines = list(describe_comparison(batch.comparison))
    assert any("Correct answers 50.0% → 0.0%, solved 50.0% → 100.0%" in line for line in lines)
    assert "  Unknown verdicts 1 → 0" in lines
