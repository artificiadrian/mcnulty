"""Turns the timelines of earlier runs into SQLite files, once. Prints names, counts and sizes, but
never what a run holds, so that any agent may start it."""

import sqlite3
from collections import Counter
from collections.abc import Iterator
from compression.zstd import ZstdError
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory

from bench.analysis.database import open_timeline
from bench.analysis.text import counted
from bench.analysis.timelines import read_story, save_facts
from bench.capture.layout import FINISHED, LIVE
from bench.capture.timeline import CopyError, Writer, finish
from bench.conversion import old_story
from bench.conversion.compare import describe_new, describe_old, differences
from bench.conversion.old_events import Finished
from bench.conversion.old_gaps import Problem
from bench.conversion.read import find_compactions, read_events
from bench.conversion.rewrite import Rewriting
from bench.locks import BusyError, batch_lock, exclusive
from bench.saved.archive import is_file, locate, open_log, packed
from bench.saved.batches import BATCH_NAME
from bench.terminal.output import Console, Mark, Style

OLD = "events.jsonl"
BACKUP = "old-timelines"
"""The folder beside the batches that gets the earlier files."""
NAMED = 5
"""How many differing parts of a run are named."""


class Outcome(StrEnum):
    CONVERTED = "converted"
    DIFFERENT = "different"
    """The new file told another story, so the earlier one stays in use."""
    UNREADABLE = "unreadable"
    """The earlier file cannot be unpacked."""
    FAILED = "failed"
    BUSY = "busy"
    """Its batch is running."""


MARKS = {
    Outcome.CONVERTED: Mark("✓", Outcome.CONVERTED, Style.GREEN),
    Outcome.DIFFERENT: Mark("✗", Outcome.DIFFERENT, Style.RED),
    Outcome.UNREADABLE: Mark("✗", Outcome.UNREADABLE, Style.RED),
    Outcome.FAILED: Mark("✗", Outcome.FAILED, Style.RED),
    Outcome.BUSY: Mark("-", Outcome.BUSY, Style.YELLOW),
}


@dataclass(frozen=True, slots=True)
class Report:
    outcome: Outcome
    detail: str = ""
    before: int = 0
    """The size of the earlier files, in bytes."""
    after: int = 0
    gaps: int = 0
    """How many rows stand for something that the tables cannot hold."""


@dataclass(frozen=True, slots=True)
class Rewritten:
    counts: Counter[str]
    story: old_story.Story


def rewrite(source: Path, folder: Path):
    """Write the timeline in `source` to `folder`. Returns also what the earlier code tells about it."""
    with open_log(source) as lines:
        compactions = find_compactions(lines)

    def told(rewriting: Rewriting) -> Iterator[old_story.Told]:
        finished = False
        saved = datetime.fromtimestamp(locate(source).stat().st_mtime, UTC)
        with open_log(source) as lines:
            for item in rewriting.store(read_events(lines), saved):
                finished |= isinstance(item, Finished)
                yield item
        if not finished:
            # The earlier code overlooked this when a gap came last.
            yield Problem.INCOMPLETE if rewriting.writer.last else Problem.EMPTY

    writer = Writer(folder / LIVE)
    with closing(writer.connection) as connection:
        rewriting = Rewriting(writer, compactions)
        _ = connection.execute("BEGIN")
        story = old_story.tell(told(rewriting))
        _ = connection.execute("COMMIT")
        finish(connection, folder)
    return Rewritten(rewriting.counts, story)


def compare(before: old_story.Story, folder: Path):
    """The names of what the finished file in `folder` tells differently."""
    after = read_story(folder)
    with open_timeline(folder) as database:
        return differences(describe_old(before), describe_new(database, after))


def convert_run(run_dir: Path, backup: Path):
    """Replace a run's earlier timeline, unless the new one tells anything else. The earlier files move to the
    folder `backup`, which must be on the same disk."""
    source = run_dir / OLD
    originals = [path for path in (source, packed(source)) if is_file(path)]
    before = sum(path.stat().st_size for path in originals)
    if backup.exists():
        return Report(Outcome.FAILED, f"{backup} is already there", before)
    backup.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=backup.parent) as work:
        try:
            rewritten = rewrite(source, Path(work))
        except EOFError, ZstdError:
            return Report(Outcome.UNREADABLE, "the packed file is damaged", before)
        except (sqlite3.Error, OSError, CopyError) as error:
            return Report(Outcome.FAILED, type(error).__name__, before)
        made = Path(work) / FINISHED
        target = run_dir / FINISHED
        # Both files are there when an earlier conversion was stopped between its last two steps.
        checked = target.parent if is_file(target) else made.parent
        if parts := compare(rewritten.story, checked):
            more = f" and {len(parts) - NAMED} more" if len(parts) > NAMED else ""
            return Report(Outcome.DIFFERENT, ", ".join(parts[:NAMED]) + more, before)
        if checked == made.parent:
            _ = made.replace(target)
    backup.mkdir()
    for path in originals:
        _ = path.replace(backup / path.name)
    save_facts(run_dir)
    counts = rewritten.counts
    parts = [counted(counts[f"{noun}s"], noun) for noun in ("turn", "request", "gap")]
    detail = f"{', '.join(parts)} added"
    return Report(Outcome.CONVERTED, detail, before, target.stat().st_size, counts["gaps"])


def find_runs(batch: Path):
    """The attempts of a batch with an earlier timeline. A task's name has two or three parts."""
    for depth in ("*/*", "*/*/*"):
        for run_dir in sorted(batch.glob(f"{depth}/[0-9]*")):
            log = run_dir / OLD
            if run_dir.name.isdecimal() and (is_file(log) or is_file(packed(log))):
                yield run_dir


def iter_reports(runs: Path) -> Iterator[tuple[str, Report]]:
    for batch in sorted(runs.glob("*")):
        if not BATCH_NAME.fullmatch(batch.name) or batch.is_symlink():
            continue
        found = list(find_runs(batch))
        if not found:
            continue
        try:
            with exclusive(batch_lock(batch), wait=False):
                for run_dir in found:
                    name = str(run_dir.relative_to(runs))
                    yield name, convert_run(run_dir, runs / BACKUP / name)
        except BusyError:
            yield batch.name, Report(Outcome.BUSY)


def megabytes(size: int):
    return f"{size / 1_000_000:.1f} MB"


def sizes(before: int, after: int):
    return f"{megabytes(before)} → {megabytes(after)}"


def convert(runs: Path, console: Console):
    """Convert every run in the folder. Returns whether no earlier timeline is left."""
    out = console.out
    outcomes: Counter[Outcome] = Counter()
    before = after = gaps = 0
    for name, report in iter_reports(runs):
        outcomes[report.outcome] += 1
        if report.outcome is Outcome.CONVERTED:
            out.row(MARKS[report.outcome], name, sizes(report.before, report.after), report.detail)
            before += report.before
            after += report.after
            gaps += report.gaps
        else:
            out.row(MARKS[report.outcome], name, note=report.detail)
    if not outcomes:
        out.line(f"No earlier timelines in {runs}")
        return True
    out.line()
    out.line(", ".join(f"{count} {outcome}" for outcome in Outcome if (count := outcomes[outcome])))
    if outcomes[Outcome.CONVERTED]:
        out.line(f"{sizes(before, after)}, {counted(gaps, 'gap')} added")
        out.line(f"The earlier files are in {runs / BACKUP}")
    return outcomes.total() == outcomes[Outcome.CONVERTED]
