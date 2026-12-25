"""What else differed between two batches, besides the results."""

from collections.abc import Iterator
from typing import Literal

from bench.saved.attempts import Unfinished
from bench.saved.batches import Batch, Snapshot


def identities(ids: set[str | None]):
    known = sorted(image for image in ids if image)
    if not known:
        return "unknown"
    label = "mixed " if len(known) > 1 else ""
    return label + ", ".join(known) + (", unknown" if None in ids else "")


def settings_changes(baseline: Batch | None, current: Batch | None):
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
    for label, old_revision, new_revision in (
        ("Runner source", baseline.runner_revision, current.runner_revision),
        ("Provider prices", baseline.pricing_revision, current.pricing_revision),
    ):
        if old_revision is None or new_revision is None:
            old = "recorded" if old_revision else "unknown"
            new = "recorded" if new_revision else "unknown"
            yield f"{label} {old} → {new}"
        elif old_revision != new_revision:
            yield f"{label} differs"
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
    old = builds(before)
    new = builds(after)
    if old != new or len(old) != 1 or None in old:
        yield f"Image IDs {identities(old)} → {identities(new)}"


type RunningSide = Literal["Baseline", "Batch", "Both batches"]


def running_side(before: Snapshot, batch: Snapshot) -> RunningSide | None:
    if before.live:
        return "Both batches" if batch.live else "Baseline"
    return "Batch" if batch.live else None
