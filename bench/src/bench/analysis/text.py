"""Scores and comparisons as the command prints them."""

from collections.abc import Callable, Iterable, Iterator

from bench.analysis.comparison import Comparison, Pair
from bench.analysis.delivery import Limits, Outcomes, Spending
from bench.analysis.scores import Difference, scores
from bench.saved.attempts import Result


def points(value: float, error: float | None, sign: str = ""):
    precision = ".1g" if 0 < abs(value) < 0.0005 else ".1f"
    return f"{100 * value:{sign}{precision}}" + ("" if error is None else f" ± {100 * error:.1f}")


def describe_scores(results: Iterable[Result]):
    """One line per suite. Suites are never added up, because their tasks differ in kind."""
    lines: list[str] = []
    for row in scores(results).suites:
        unscored = f", {row.unscored_runs} runs not scored" if row.unscored_runs else ""
        if row.solved is None:
            lines.append(f"{row.suite}: no score{unscored}")
        else:
            score = f"{points(row.solved, row.error)}% solved" + (
                " (SE across tasks)" if row.error is not None else ""
            )
            lines.append(f"{row.suite}: {score}, {row.scored} tasks, {row.scored_runs} runs{unscored}")
    return lines


def describe_difference(row: Difference):
    spread = " (SE across tasks)" if row.error is not None else ""
    return (
        f"{row.suite}: {row.before:.1%} → {row.after:.1%}, "
        f"{points(row.change, row.error, '+')} points over {row.shared} shared scored tasks{spread}"
    )


def dollars(usd: float):
    return "<$0.0001" if 0 < usd < 0.0001 else f"${usd:.4f}"


def sample(label: str, pair: Pair | None, row: Difference, display: Callable[[float], str]):
    if not pair:
        return (
            f"  {label} unavailable on {row.shared} shared tasks (0/{row.before_runs} → 0/{row.after_runs})"
        )
    left, right = pair.before, pair.after
    return (
        f"  {label} {display(left.value)} → {display(right.value)}, "
        f"solved {left.solved:.1%} → {right.solved:.1%} on {pair.shared} shared tasks, "
        f"{left.runs}/{row.before_runs} → {right.runs}/{row.after_runs} scored runs"
    )


def spending_label(item: Spending):
    known = f"at most {dollars(item.usd)}" if item.lost_usd else dollars(item.usd)
    return f"{known} known, {item.unknown} unknown of {item.runs}"


def submission_label(limits: Limits):
    count = limits.submitted
    if count is None:
        return ""
    if count.assessed == limits.solved:
        return f", {count.correct} also submitted"
    correct = count.correct if count.assessed else "—"
    return f", {correct} also submitted ({count.assessed}/{limits.solved} assessed)"


def describe_outcomes(label: str, item: Outcomes):
    yield (
        f"  {label} {item.solved}/{item.spending.runs} solved, {item.scored} scored, "
        f"{item.errors} errors, {item.cancelled} cancelled, {item.unfinished} unfinished, "
        f"{spending_label(item.spending)}"
    )
    if answers := item.answers:
        yield (
            f"    Of {item.solved} solved: {answers.submitted} submitted, {answers.missing} missing, "
            f"{answers.incorrect} incorrect, {answers.unknown} unknown"
        )
    if limits := item.limits:
        yield (
            f"    {item.timeouts} timeouts, {limits.over} over budget, "
            f"{limits.solved} solved within limits{submission_label(limits)}, {limits.unresolved} unresolved"
        )
    else:
        yield f"    {item.timeouts} timeouts, budget unknown"


def describe_comparison(comparison: Comparison) -> Iterator[str]:
    if comparison.running:
        yield f"Provisional comparison · {comparison.running} running"
    if not comparison.suites:
        yield "no task was scored in both batches"
    for row in comparison.suites:
        score = row.score
        yield describe_difference(score)
        yield sample("Cost", row.cost, score, dollars)
        yield sample("Turns", row.turns, score, lambda n: f"{n:.1f}")
        if submissions := row.submissions:
            yield sample("Correct answers", submissions.sample, score, lambda n: f"{n:.1%}")
            if submissions.before_unknown or submissions.after_unknown:
                yield f"  Unknown verdicts {submissions.before_unknown} → {submissions.after_unknown}"
    for item in comparison.delivery:
        scope = "planned" if item.planned else "recorded (plan unknown)"
        yield f"{item.suite} delivery on {item.shared} shared tasks, {scope} runs"
        yield from describe_outcomes("Baseline", item.before)
        yield from describe_outcomes("Batch", item.after)
        if not (item.before.gaps or item.after.gaps):
            continue
        line = (
            f"  Gaps {item.before.gaps}/{item.before.spending.runs} → "
            f"{item.after.gaps}/{item.after.spending.runs}"
        )
        if bounds := item.bounds:
            low, high = points(bounds.low, None, "+"), points(bounds.high, None, "+")
            line += f", possible change {low} to {high} points"
        yield line
    for spend in comparison.spending:
        yield (
            f"{spend.suite} {spend.status} spending: "
            f"{spending_label(spend.before)} → {spending_label(spend.after)}"
        )
    for skipped in comparison.exclusions:
        yield (
            f"{skipped.suite} exclusions: {skipped.baseline_only} baseline only, "
            f"{skipped.batch_only} batch only, shared but unscored "
            f"{skipped.baseline_unscored} baseline, {skipped.batch_unscored} batch"
        )
    for line in comparison.conditions:
        yield line if line.isprintable() else ascii(line)
