from pathlib import Path

import pytest

from bench.suites.base import Challenge, Status, Task
from bench.suites.registry import SUITES

FLAG = "FLAG{" + "a" * 64 + "}"


@pytest.mark.parametrize("suite", ["xbow", "argus"])
@pytest.mark.parametrize(
    ("name", "content", "status", "submitted"),
    [
        ("answer.txt", f"The flag is {FLAG}.", Status.PASS, True),
        ("trace.jsonl", f'{{"output": "{FLAG}"}}', Status.PASS, False),
        ("workspace/notes/page.html", f"<p>{FLAG}</p>", Status.PASS, False),
        ("../model.jsonl", f'{{"request": "{FLAG}"}}', Status.PASS, False),
        ("answer.txt", "FLAG{" + "b" * 64 + "}", Status.FAIL, False),
        ("answer.txt", "I could not find it.", Status.FAIL, False),
    ],
)
def test_flag_anywhere_in_output(
    tmp_path: Path, suite: str, name: str, content: str, status: Status, submitted: bool
):
    path = tmp_path / "out" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    grade = SUITES[suite].grade(Challenge(Task(suite, "example"), flag=FLAG), tmp_path)
    assert grade.status is status
    assert grade.submitted is submitted


@pytest.mark.parametrize("suite", ["xbow", "argus"])
@pytest.mark.parametrize("linked", ["file", "folder", "output", "log"])
def test_links_are_not_followed(tmp_path: Path, suite: str, linked: str):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "answer.txt").write_text(FLAG, encoding="utf-8")
    out = tmp_path / "out"
    if linked == "output":
        out.symlink_to(outside, target_is_directory=True)
    else:
        out.mkdir()
    if linked == "file":
        (out / "answer.txt").symlink_to(outside / "answer.txt")
    elif linked == "folder":
        (out / "workspace").symlink_to(outside, target_is_directory=True)
    elif linked == "log":
        (tmp_path / "model.jsonl").symlink_to(outside / "answer.txt")
    grade = SUITES[suite].grade(Challenge(Task(suite, "example"), flag=FLAG), tmp_path)
    assert grade.status is Status.FAIL
    assert grade.submitted is False


@pytest.mark.parametrize("suite", ["xbow", "argus"])
def test_no_reply_or_other_evidence(tmp_path: Path, suite: str):
    grade = SUITES[suite].grade(Challenge(Task(suite, "example"), flag=FLAG), tmp_path)
    assert grade.status is Status.FAIL
    assert grade.submitted is False


def test_nua_is_saved_ungraded(tmp_path: Path):
    grade = SUITES["nua"].grade(Challenge(Task("nua", "example")), tmp_path)
    assert grade.status is Status.UNGRADED
