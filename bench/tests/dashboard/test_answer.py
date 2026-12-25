import os

import pytest
from timelines import BATCH, result

from bench.dashboard.answer import PREVIEW_BYTES, Preview, saved_answer
from bench.dashboard.library import Library
from bench.saved.batches import attempt_folder, save_summary
from bench.verdicts import Status


@pytest.mark.parametrize("task", ["xbow/b", "external/sample"])
def test_saved_answer_is_independent_of_the_timeline(library: Library, task: str):
    folder = library.root / BATCH
    row = result(task, Status.FAIL)
    save_summary(folder, [row])
    out = attempt_folder(folder, row.planned) / "out"
    (out / "workspace").mkdir(parents=True)
    file = out / "workspace/report.md"
    assert saved_answer(folder, row, live=False) == "missing"
    _ = file.write_bytes(b"")
    assert saved_answer(folder, row, live=False) == Preview(text="", truncated=False)
    _ = file.write_bytes(b"x" * (PREVIEW_BYTES + 1))
    detail = library.run(BATCH, row.planned.task, 1)
    assert detail
    assert not detail.timeline
    assert detail.saved_answer == Preview(text="x" * PREVIEW_BYTES, truncated=True)
    assert saved_answer(folder, result("xbow/b", Status.INCOMPLETE), live=True) is None


@pytest.mark.parametrize("kind", ["directory", "workspace", "file", "hardlink", "pipe", "folder"])
def test_answer_preview_rejects_links_and_special_files(library: Library, kind: str):
    folder = library.root / BATCH
    row = result("xbow/a", Status.FAIL)
    run = attempt_folder(folder, row.planned)
    out = run / "out"
    other = run / "report.md"
    _ = other.write_bytes(b"outside")
    if kind == "directory":
        out.symlink_to(run)
    else:
        out.mkdir()
        if kind == "workspace":
            (out / "workspace").symlink_to(run)
        else:
            (out / "workspace").mkdir()
        file = out / "workspace/report.md"
        if kind == "file":
            file.symlink_to(other)
        elif kind == "hardlink":
            file.hardlink_to(other)
        elif kind == "folder":
            file.mkdir()
        elif kind == "pipe":
            os.mkfifo(file)
    assert saved_answer(folder, row, live=False) == "unavailable"
