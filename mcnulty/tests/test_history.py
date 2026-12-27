"""The module with which the model searches its calls, and the files McNulty saves for it."""

import os
import pydoc
import re
from pathlib import Path
from typing import cast

import pytest

from mcnulty import archive, history
from mcnulty.kernel.capture import HEAD_BYTES, OUTPUT_BYTES, call_file
from mcnulty.notebook import Cell

LAST = Cell(200, "history.find('x')", "", 0)
"""The call that searches."""


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The module reads calls/ beside itself, which in a run is the workspace."""
    (tmp_path / "calls").mkdir()
    monkeypatch.setattr(history, "CALLS", tmp_path / "calls")
    return tmp_path


def load(workspace: Path, *cells: Cell, notes: str = "Nothing yet."):
    """The files after a run made these calls and its context was shortened."""
    for cell in (*cells, LAST):
        file = call_file(workspace, cell.number)
        _ = file.with_suffix(".py").write_text(cell.code, "utf-8")
        _ = file.write_text(cell.output, "utf-8")
    assert archive.keep(workspace, cells, notes)


def test_find_reads_every_text_oldest_first(workspace: Path):
    load(
        workspace,
        Cell(1, "login()", "ok\n\tlogin: \x1b[1mdone\nlogin again", 0, "The login may work."),
        Cell(2, "pass", "LOGIN", 1),
        notes="No login yet.",
    )
    assert repr(history.find("login")).splitlines() == [
        "call 1 reasoning: The login may work.",
        "call 1 code: login()",
        "call 1 output: login: [1mdone (+1 more)",
        "call 2 output: LOGIN",
        "call 2 notes: No login yet.",
    ]
    assert repr(history.find("LOGIN", flags=0)) == "call 2 output: LOGIN"
    assert repr(history.find(re.compile("LOGIN"))) == "call 2 output: LOGIN"
    everything = history.find("login")
    assert history.find(re.compile("LOGIN"), re.IGNORECASE) == everything
    assert history.find(re.compile("LOGIN"), flags=re.IGNORECASE) == everything
    assert repr(history.find("absent")) == "nothing found"


def test_find_in_chosen_calls_shows_each_match(workspace: Path):
    load(workspace, Cell(1, "", "a token\nb token", 0), Cell(2, "", "token " * 30, 0))
    assert repr(history.find("token", calls=1)).splitlines() == [
        "call 1 output: a token",
        "call 1 output: b token",
    ]
    found = history.find("token", 2)
    assert len(found) == history.CLOSE.matches
    assert [match.count for match in found[-2:]] == [1, 11]


def test_a_broken_pattern_is_searched_as_text(workspace: Path):
    load(workspace, Cell(1, "", "see login(x)", 0))
    remark, line = repr(history.find("login(")).splitlines()
    assert remark.startswith("[not a regular expression (")
    assert remark.endswith("), so searched as plain text]")
    assert line == "call 1 output: see login(x)"
    assert "plain text" in repr(history.find("absent("))


def test_a_call_can_be_named_in_many_ways(workspace: Path):
    load(workspace, *[Cell(number, f"x{number}", "", 0) for number in range(1, 5)], notes="x4")
    two, note = history.call(2), history.notes()[0]
    ways: list[tuple[history.Calls, list[int]]] = [
        (2, [2]),
        ("0002", [2]),
        (two, [2]),
        (note, [4]),
        (history.find("x2"), [2]),
        ([4, "2", (two, [note, 1])], [1, 2, 4]),
        (range(1, 4), [1, 2, 3]),
        ((number for number in (3, 3)), [3]),
        ([], []),
        (history.find("absent"), []),
    ]
    for calls, numbers in ways:
        found = history.find("x", calls=calls)
        assert sorted({match.number for match in found}) == numbers
    assert [match.number for match in history.find("x", 1, [3])] == [1, 3]
    # A flag is a number, but not a call.
    assert len(history.find("X", re.IGNORECASE)) == 5
    assert history.call("2") == history.call(history.find("x2")[0]) == two
    assert [call.number for call in history.call([3, 1])] == [1, 3]
    assert [call.number for call in history.call(3, 1)] == [1, 3]
    wrongs: list[object] = ["two", 1.5, b"2", [1, None]]
    for wrong in wrongs:
        with pytest.raises(TypeError, match="is no call; pass a number"):
            _ = history.find("x", calls=cast("history.Calls", wrong))
    with pytest.raises(LookupError, match="there is no call 7, 9"):
        _ = history.find("x", calls=[1, 9, 7])


def test_many_matches_are_counted(workspace: Path):
    load(workspace, *[Cell(number, "token" * 20, "", 0) for number in range(100, 190)])
    found = history.find("token")
    lines = repr(found).splitlines()
    left = 90 - (len(lines) - 1)
    assert len(found) == 90
    assert lines[-1].startswith(f"… {left} more, from call {190 - left} on.")
    assert len(repr(found).encode()) < OUTPUT_BYTES


def test_several_calls_fit_in_a_reply(workspace: Path):
    load(workspace, *[Cell(number, "c" * 9000, "o" * 9000, 0, "r" * 9000) for number in range(1, 80)])
    for calls in (range(1, 3), range(1, 6), range(1, 80)):
        assert len(repr(history.call(calls)).encode()) < OUTPUT_BYTES
    assert len(repr(history.call(1)).encode()) < 5000


@pytest.mark.parametrize("data", ["語".encode() * 9000, b"\xff" * 9000, b"\xff" * 4000])
def test_a_shown_call_is_measured_in_bytes(workspace: Path, data: bytes):
    load(workspace, *[Cell(number, "語" * 9000, "", 0, "語" * 9000) for number in range(1, 4)])
    for number in range(1, 4):
        _ = call_file(workspace, number).write_bytes(data)
    assert len(repr(history.call(1)).encode()) < 5200
    assert len(repr(history.call([1, 2, 3])).encode()) < OUTPUT_BYTES


@pytest.mark.parametrize("offset", [-6, -3, 0, 3])
@pytest.mark.parametrize("border", [history.BLOCK, history.BLOCK - history.OVERLAP])
def test_a_match_across_blocks_counts_once(workspace: Path, border: int, offset: int):
    output = "x" * (border + offset) + "needle" + "y" * history.BLOCK
    load(workspace, Cell(1, "", output, 0))
    assert repr(history.find("needle")) == f"call 1 output: {'x' * 40}needle{'y' * 74}"
    # A block starts in the middle of the line, which is no start of a line.
    assert repr(history.find("^.")).splitlines()[0] == f"call 1 output: {'x' * 80}"
    assert repr(history.find("x{3}needley{3}")) == f"call 1 output: {'x' * 43}needle{'y' * 71}"


def test_a_call_shows_the_ends_of_its_output(workspace: Path):
    load(workspace, Cell(1, "print()", "a" * 5000 + "b" * 5000, 3, "Why not."))
    call = history.call(1)
    assert (call.returncode, call.exit, call.reasoning, len(call.output)) == (3, 3, "Why not.", 10_000)
    shown = repr(call)
    assert shown.startswith(
        "--- call 1, exit 3\n--- reasoning\nWhy not.\n--- code\nprint()\n--- output, in full in "
    )
    assert shown.endswith(f"{'a' * 2242}\n[… 5516 bytes cut …]\n{'b' * 2242}")
    with pytest.raises(LookupError, match=r"there is no call 7; .* holds calls 1 to 200"):
        _ = history.call(7)


def test_help_fits_in_a_reply():
    text = pydoc.plain(pydoc.render_doc(history))
    assert len(text.encode()) < HEAD_BYTES
    assert all(f"    {name}(" in text for name in ("find", "call", "notes"))
    assert not re.search(r"^    _\w+\(", text, re.MULTILINE)


def test_missing_and_broken_files(workspace: Path):
    load(workspace, *[Cell(number, "code", "", 0, "Because.") for number in range(1, 5)])
    calls = workspace / "calls"
    for number, text in ((1, "{"), (2, "[]"), (3, '{"exit": null, "reasoning": 1}')):
        _ = (calls / f"{number:04d}.json").write_text(text, "utf-8")
    (calls / "0004.json").unlink()
    (calls / "0004.out").unlink()
    _ = (calls / "0002.out").write_bytes(b"\xff bad")
    assert [history.call(number).exit for number in range(1, 5)] == [None] * 4
    assert repr(history.call(4)).startswith("--- call 4, exit unknown\n--- code\ncode\n")
    assert repr(history.call(4)).endswith("(not saved)")
    with pytest.raises(FileNotFoundError, match="the output of call 4 is not saved"):
        _ = history.call(4).output
    gone = "[not searched, because their output is gone, calls: 4]"
    assert repr(history.find("absent")).splitlines() == [gone, "nothing found"]
    assert repr(history.find("absent", calls=1)) == "nothing found"
    assert "\ufffd bad" in repr(history.find("bad"))
    for file in calls.iterdir():
        file.unlink()
    assert repr(history.find("code")) == "nothing found"
    assert repr(history.notes()) == "nothing found"
    with pytest.raises(LookupError, match="holds no calls"):
        _ = history.call(1)


def test_a_search_names_outputs_saved_only_in_part(workspace: Path):
    load(workspace, *[Cell(number, "", "start", 0, whole=number > 12) for number in range(1, 15)])
    remark = repr(history.find("absent")).splitlines()[0]
    assert remark.startswith("[searched only in part, because the rest was not saved, calls: 1, 2, 3,")
    assert remark.endswith(" 10 and 2 more]")
    assert "saved only in part in " in repr(history.call(1))
    assert "in full in " in repr(history.call(13))


def test_saving_survives_what_model_code_left_behind(tmp_path: Path):
    calls = tmp_path / "calls"
    calls.mkdir()
    outside = tmp_path / "outside"
    _ = outside.write_text("untouched", "utf-8")
    os.mkfifo(calls / "0001.json")
    (calls / "0002.json").symlink_to(outside)
    (calls / "0003.json").mkdir()
    cells = [Cell(number, "", "", 0, "Because.") for number in range(1, 4)]
    assert archive.keep(tmp_path, cells, "Broken \ud800 text.")
    assert (calls / "0001.json").read_text("utf-8") == '{"exit": 0, "reasoning": "Because.", "whole": true}'
    assert outside.read_text("utf-8") == "untouched"
    assert (calls / "0003.notes.md").read_text("utf-8") == "Broken ? text."
    assert not [file for file in (*tmp_path.iterdir(), *calls.iterdir()) if file.name.startswith(".")]


def test_a_changed_module_stays_and_a_deleted_one_returns(tmp_path: Path):
    module = tmp_path / "history.py"
    assert archive.keep(tmp_path, [LAST], "x")
    changed = module.read_text("utf-8") + "\nmine = 1\n"
    _ = module.write_text(changed, "utf-8")
    assert archive.keep(tmp_path, [LAST], "x")
    assert module.read_text("utf-8") == changed
    module.unlink()
    assert archive.keep(tmp_path, [LAST], "x")
    module.unlink()
    os.mkfifo(module)
    assert not archive.keep(tmp_path, [LAST], "x")


def test_a_full_disk_loses_only_the_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def full(*_: object):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_bytes", full)
    assert not archive.keep(tmp_path, [LAST], "x")
