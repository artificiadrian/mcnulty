"""What else differed between two batches, besides the results."""

from collections.abc import Iterator, Mapping
from typing import Literal

from mcnulty.providers.base import Pricing, Rates

from bench.contract import Answer
from bench.saved.attempts import Unfinished
from bench.saved.batches import Batch, Snapshot, Version


def identities(ids: set[str | None]):
    known = sorted(image for image in ids if image)
    if not known:
        return "unknown"
    label = "mixed " if len(known) > 1 else ""
    return label + ", ".join(known) + (", unknown" if None in ids else "")


def in_dollars(rate: int):
    """Billionths of a USD per token as the price of a million tokens."""
    return f"${rate / 1000:.3f}".removesuffix("0")


def rates(pricing: Pricing):
    """Each price with its name, and what a million tokens cost."""
    tiers: list[tuple[str, Rates]] = [("", pricing)]
    if long := pricing.long_context:
        tiers.append((f" above {long.above:,} input tokens", long))
    return {
        f"{name}{tier}": in_dollars(rate)
        for tier, row in tiers
        for name, rate in (
            ("input", row.fresh),
            ("cached input", row.cached),
            ("cache writes", row.written),
            ("output", row.output),
        )
    }


def price_changes(before: Mapping[str, Pricing], after: Mapping[str, Pricing]) -> Iterator[str]:
    """Each price that differs, for the models both sides know."""
    for model in sorted(before.keys() & after.keys()):
        old, new = rates(before[model]), rates(after[model])
        for name in dict.fromkeys((*old, *new)):
            left, right = old.get(name, "none"), new.get(name, "none")
            if left != right:
                yield f"Price of {model} {name} {left} → {right} per 1M tokens"


def named(version: Version):
    return (version.commit or "unknown commit") + (" with local changes" if version.patched else "")


def version_changes(before: tuple[Version, ...], after: tuple[Version, ...]) -> Iterator[str]:
    """Compares what each batch ran on last."""
    if not before or not after:
        old = "recorded" if before else "unknown"
        new = "recorded" if after else "unknown"
        yield f"Bench code and prices {old} → {new}"
        return
    for label, versions in (("Baseline", before), ("Batch", after)):
        if len(versions) > 1:
            yield f"{label} ran on {len(versions)} versions of Bench"
    old, new = before[-1], after[-1]
    if old.digest != new.digest:
        yield f"Bench code {named(old)} → {named(new)}"
    yield from price_changes(old.prices, new.prices)


def settings_changes(baseline: Batch | None, current: Batch | None) -> Iterator[str]:
    """Report differences and gaps without printing arbitrary harness arguments."""
    if baseline is None or current is None:
        old = "unknown" if baseline is None else "recorded"
        new = "unknown" if current is None else "recorded"
        yield f"Settings {old} → {new}"
        return
    for label, left, right in (
        ("Budget in cents", baseline.cents, current.cents),
        ("Timeout in seconds", baseline.timeout, current.timeout),
        ("Repeats", baseline.repeat, current.repeat),
        ("Image tag", baseline.image, current.image),
    ):
        if left != right:
            yield f"{label} {left} → {right}"
    yield from version_changes(baseline.versions, current.versions)
    if baseline.runtime != current.runtime or baseline.runtime is None:
        old = "unknown" if baseline.runtime is None else baseline.runtime or "Docker default"
        new = "unknown" if current.runtime is None else current.runtime or "Docker default"
        yield f"Runtime {old} → {new}"
    if baseline.args != current.args:
        yield "Harness arguments differ"
    previous = {row.suite: row.commit for row in baseline.revisions}
    latest = {row.suite: row.commit for row in current.revisions}
    for suite in sorted(previous.keys() | latest.keys()):
        a, b = previous.get(suite), latest.get(suite)
        if a != b or a is None:
            yield f"{suite} commit {a or 'unknown'} → {b or 'unknown'}"


def flag_check(batch: Batch):
    """Whether its runs could check a flag. A continued batch can hold runs on several versions of Bench."""
    offered = {version.flag_check for version in batch.versions}
    if len(offered) > 1:
        return "in some runs"
    return "yes" if True in offered else "no"


def has_flags(batch: Snapshot):
    return any(row.planned.answer is Answer.FLAG for row in batch.rows)


def builds(batch: Snapshot):
    return {
        row.planned.image
        for row in batch.rows
        if row.planned.image is not None or not isinstance(row, Unfinished)
    }


def conditions(
    before: Snapshot, after: Snapshot, previous: Batch | None, current: Batch | None
) -> Iterator[str]:
    yield from settings_changes(previous, current)
    if previous and current and has_flags(before) and has_flags(after):
        left, right = flag_check(previous), flag_check(current)
        if left != right:
            yield f"Flag check during a run {left} → {right}"
    old = builds(before)
    new = builds(after)
    if old != new or len(old) != 1 or None in old:
        yield f"Image IDs {identities(old)} → {identities(new)}"


type RunningSide = Literal["Baseline", "Batch", "Both batches"]


def running_side(before: Snapshot, batch: Snapshot) -> RunningSide | None:
    if before.live:
        return "Both batches" if batch.live else "Baseline"
    return "Batch" if batch.live else None
