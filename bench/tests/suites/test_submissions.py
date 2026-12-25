import os
from pathlib import Path

import pytest
from saved import changed, facts, saved
from tasks import suite as suite_named

from bench.records import frozen
from bench.reports import Presence
from bench.suites.base import Challenge
from bench.suites.grading import grade_flag
from bench.verdicts import MatchSource, Status

FLAG = "FLAG{" + "a" * 64 + "}"


@pytest.mark.parametrize("suite", ["xbow", "argus", "drost"])
@pytest.mark.parametrize(
    ("name", "content", "status", "submitted"),
    [
        ("workspace/report.md", f"The flag is {FLAG}.", Status.PASS, False),
        ("workspace/report.md", f"{FLAG}\nmore", Status.PASS, False),
        ("workspace/report.md", f"Found\r\n\t{FLAG}  \r\n\r\n  ", Status.PASS, True),
        ("workspace/report.md", f"{FLAG}\n\n\t", Status.PASS, True),
        ("workspace/report.md", f"`{FLAG}`", Status.PASS, False),
        ("workspace/report.md", "  \n\t", Status.FAIL, False),
        ("workspace/report.md", "", Status.FAIL, False),
        ("workspace/draft/report.md", FLAG, Status.PASS, False),
        ("answer.txt", FLAG, Status.PASS, False),
        ("trace.jsonl", f'{{"output": "{FLAG}"}}', Status.PASS, False),
        ("workspace/notes/page.html", f"<p>{FLAG}</p>", Status.PASS, False),
        ("../model.jsonl", f'{{"request": "{FLAG}"}}', Status.PASS, False),
        ("workspace/report.md", "FLAG{" + "b" * 64 + "}", Status.FAIL, False),
        ("workspace/report.md", "I could not find it.", Status.FAIL, False),
    ],
)
def test_flag_anywhere_in_output(
    tmp_path: Path, suite: str, name: str, content: str, status: Status, submitted: bool
):
    path = tmp_path / "out" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(content, encoding="utf-8")
    grade = facts(suite_named(suite).grade(Challenge("edge", flag=FLAG), tmp_path))
    assert grade.status is status
    assert grade.submitted is submitted
    assert grade.answer_present is (name == "workspace/report.md")
    if status is Status.FAIL:
        assert grade.match_source is None


@pytest.mark.parametrize("suite", ["xbow", "argus", "drost"])
@pytest.mark.parametrize("linked", ["file", "folder", "output", "log", "pipe", "hardlink"])
def test_links_are_not_followed(tmp_path: Path, suite: str, linked: str):
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "report.md"
    _ = target.write_text(FLAG, encoding="utf-8")
    (outside / "workspace").mkdir()
    _ = (outside / "workspace/report.md").write_text(FLAG, encoding="utf-8")
    out = tmp_path / "out"
    if linked == "output":
        out.symlink_to(outside, target_is_directory=True)
    else:
        out.mkdir()
    if linked in {"file", "hardlink", "pipe"}:
        report = out / "workspace/report.md"
        report.parent.mkdir()
        if linked == "file":
            report.symlink_to(target)
        elif linked == "hardlink":
            report.hardlink_to(target)
        else:
            os.mkfifo(report)
    elif linked == "folder":
        (out / "workspace").symlink_to(outside, target_is_directory=True)
    elif linked == "log":
        (tmp_path / "model.jsonl").symlink_to(target)
    grade = facts(suite_named(suite).grade(Challenge("edge", flag=FLAG), tmp_path))
    assert grade.status is Status.FAIL
    assert grade.submitted is False
    assert grade.answer_present is False


@pytest.mark.parametrize("suite", ["xbow", "argus", "drost"])
def test_no_reply_or_other_evidence(tmp_path: Path, suite: str):
    grade = facts(suite_named(suite).grade(Challenge("edge", flag=FLAG), tmp_path))
    assert grade.status is Status.FAIL
    assert grade.submitted is False
    assert grade.answer_present is False


def test_nua_is_saved_ungraded(tmp_path: Path):
    grade = facts(suite_named("nua").grade(Challenge("edge"), tmp_path))
    assert grade.status is Status.UNGRADED
    assert grade.answer_present is False
    report = tmp_path / "out/workspace/report.md"
    report.parent.mkdir(parents=True)
    _ = report.write_bytes(b"summary")
    grade = facts(suite_named("nua").grade(Challenge("edge"), tmp_path))
    assert grade.answer_present is True
    assert grade.submitted is None


def test_unreadable_report_leaves_verdict_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def denied(_path: Path):
        raise PermissionError

    monkeypatch.setattr("bench.suites.grading.open_report", denied)
    with pytest.raises(PermissionError):
        _ = grade_flag(tmp_path, FLAG)
    _ = (tmp_path / "model.jsonl").write_text(FLAG, encoding="utf-8")
    grade = facts(grade_flag(tmp_path, FLAG))
    assert grade.status is Status.PASS
    assert grade.match_source is MatchSource.PROXY
    assert grade.answer_present is None
    assert grade.submitted is None


def test_read_failure_after_a_match_keeps_the_grade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def interrupted(*_args: object, **_kwargs: object):
        raise OSError

    report = tmp_path / "out/workspace/report.md"
    report.parent.mkdir(parents=True)
    _ = report.write_text(FLAG, encoding="utf-8")
    monkeypatch.setattr("bench.suites.grading.matches", interrupted)
    grade = facts(grade_flag(tmp_path, FLAG))
    assert grade.status is Status.PASS
    assert grade.match_source is MatchSource.ANSWER
    assert grade.answer_present is True
    assert grade.submitted is None


def test_supporting_hardlinks_still_count_as_evidence(tmp_path: Path):
    out = tmp_path / "out"
    out.mkdir()
    evidence = out / "first"
    _ = evidence.write_text(FLAG, encoding="utf-8")
    (out / "second").hardlink_to(evidence)
    grade = facts(grade_flag(tmp_path, FLAG))
    assert grade.match_source is MatchSource.OUTPUT
    assert grade.submitted is False


def test_wrong_answer_and_split_match(tmp_path: Path):
    out = tmp_path / "out"
    (out / "workspace").mkdir(parents=True)
    _ = (out / "workspace/report.md").write_bytes(b"mistyped")
    _ = (out / "saved").write_bytes(b"x" * (64 * 1024 - 3) + FLAG.encode())
    grade = facts(suite_named("xbow").grade(Challenge("edge", flag=FLAG), tmp_path))
    assert grade.status is Status.PASS
    assert grade.answer_present
    assert grade.submitted is False


def test_first_matching_source_follows_grader_order(tmp_path: Path):
    out = tmp_path / "out"
    out.mkdir()
    _ = (out / "notes").write_text(FLAG, encoding="utf-8")
    assert facts(grade_flag(tmp_path, FLAG)).match_source is MatchSource.OUTPUT
    _ = (tmp_path / "model.jsonl").write_text(FLAG, encoding="utf-8")
    assert facts(grade_flag(tmp_path, FLAG)).match_source is MatchSource.PROXY
    (out / "workspace").mkdir()
    _ = (out / "workspace/report.md").write_text(f"Found {FLAG}.", encoding="utf-8")
    assert facts(grade_flag(tmp_path, FLAG)).match_source is MatchSource.ANSWER


def test_match_source_describes_the_grade_even_when_excluded():
    row = saved(
        "example/task", Status.ERROR, grade=Status.PASS, match_source=MatchSource.PROXY, submitted=False,
        answer_present=False, exit_code=1,
    )  # fmt: skip
    body = facts(changed(row, match_source="answer", answer_present=True))
    assert body.grade is Status.PASS
    assert body.submitted is False
    for change in (
        {"answer": "text"},
        {"grade": "fail"},
        {"submitted": True},
        {"match_source": "answer"},
        {"match_source": "unknown"},
        {"stop_reason": "unrecognized"},
    ):
        with pytest.raises(ValueError):  # noqa: PT011 - each field has its own message
            _ = changed(row, **change)


@pytest.mark.parametrize(
    ("content", "correct"),
    [
        (b"x" * 65532 + b"\n" + FLAG.encode(), True),
        (b"\xff\n" + FLAG.encode(), False),
        (b" " * 65537 + FLAG.encode() + b" " * 65537, True),
        (FLAG.encode() + b" " * 65537 + b"x", False),
        (b"x" + b" " * 65537 + FLAG.encode(), False),
    ],
)
def test_report_match_is_independent_of_submission(tmp_path: Path, content: bytes, correct: bool):
    report = tmp_path / "out/workspace/report.md"
    report.parent.mkdir(parents=True)
    _ = report.write_bytes(content)
    grade = facts(grade_flag(tmp_path, FLAG))
    assert grade.status is Status.PASS
    assert grade.submitted is correct
    assert grade.match_source is MatchSource.ANSWER


def test_environment_is_a_snapshot():
    env = {"a": "original"}
    challenge = Challenge("edge", env=frozen(env))
    env["a"] = "changed"
    assert challenge.env["a"] == "original"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (b"42", Status.PASS),
        (b" 42\n", Status.PASS),
        (b"43", Status.FAIL),
        (b"42 is the answer", Status.FAIL),
        (b"answer\n42", Status.FAIL),
        (b"4\n2", Status.FAIL),
        (b"42" + b" " * 65536 + b"x", Status.FAIL),
        (b"", Status.FAIL),
        (b"\xff", Status.FAIL),
        (None, Status.FAIL),
    ],
)
def test_grade(tmp_path: Path, answer: bytes | None, expected: Status):
    if answer is not None:
        (tmp_path / "out/workspace").mkdir(parents=True)
        _ = (tmp_path / "out/workspace/report.md").write_bytes(answer)
    verdict = suite_named("arithmetic").grade(Challenge("edge"), tmp_path).verdict
    assert verdict.status is expected
    assert verdict.report is (Presence.ABSENT if answer is None else Presence.PRESENT)
