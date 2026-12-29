import errno
import io
from pathlib import Path
from typing import override

import pytest
from screens import terminal

from bench.analysis.text import counted, dollars, span
from bench.terminal.output import Mark, Style, cells, clean, clip, read_console, read_output, wrap

GOOD = Mark("✓", "solved", Style.GREEN)
HOME = str(Path.home())


def piped():
    out, err = io.StringIO(), io.StringIO()
    return out, err, read_console(out, err, {})


def test_control_codes_are_shown_and_never_sent():
    hostile = "a\x1b[2J\x9b1m\r\nb\x07\u202e\udc80é日"
    assert clean(hostile) == r"a\x1b[2J\x9b1m\r\nb\x07\u202e\udc80é日"
    out, _, console = piped()
    console.out.line(hostile)
    console.out.row(GOOD, hostile, note=hostile)
    console.out.command(hostile)
    assert all(line.isprintable() for line in out.getvalue().splitlines())
    assert len(out.getvalue().splitlines()) == 3


def test_the_home_folder_is_short_where_a_shell_expands_it():
    output = piped()[2].out
    assert output.text(f"in {HOME}/a ({HOME}/b)") == "in ~/a (~/b)"
    for kept in (f"cd '{HOME}/a b'", f"/mnt{HOME}/a", f"{HOME}-other/a"):
        assert output.text(kept) == kept


def test_text_is_measured_in_columns():
    assert (cells("a日e\u0301"), clip("日本語", 5), clip("日本", 4)) == (4, "日本…", "日本")
    assert wrap("  one two three", 9, "    ") == ["  one two", "    three"]
    path = "/a/very/long/path"
    assert wrap(f"see {path} there", 10) == ["see", path, "there"]
    hint = "a is not downloaded. Run: uv run bench fetch a"
    assert wrap(hint, 40) == ["a is not downloaded. Run:", "uv run bench fetch a"]


@pytest.mark.parametrize(
    ("environ", "live", "color"),
    [
        ({}, True, True),
        ({"NO_COLOR": ""}, True, True),
        ({"NO_COLOR": "1"}, True, False),
        ({"TERM": "dumb"}, False, False),
    ],
)
def test_color_and_updates_need_a_terminal(environ: dict[str, str], live: bool, color: bool):
    with terminal(80, environ) as (seen, console):
        assert (console.out.live, console.out.color) == (live, color)
        console.out.row(GOOD, "a/b", note="because")
    assert ("\x1b" in seen.text) == color
    assert "solved" in seen.text
    plain = read_output(io.StringIO(), environ)
    assert (plain.live, plain.color, plain.columns) == (False, False, None)


def test_what_is_colored():
    with terminal(80, {}) as (seen, console):
        out = console.out
        out.row(GOOD, "a/b", "1/2", "9s", note="1/2")
        out.line("1/2 is odd. Run: uv run bench fetch a", style=Style.RED, parts={"odd": Style.BOLD})
        out.lines(["a  1 task", "  a/b"], heading=Style.BOLD)
        out.command("docker ps")
        out.line("[31m \x1b[2J", parts={"\x1b[2J": Style.CYAN, "": Style.RED, "31": Style.DIM})
    assert seen.text.splitlines() == [
        "  \x1b[32m✓ solved\x1b[0m    a/b  \x1b[2m1/2  9s\x1b[0m  1/2",
        "\x1b[31m1/2 is \x1b[0m\x1b[1modd\x1b[0m\x1b[31m. Run: \x1b[0m\x1b[36muv run bench fetch a\x1b[0m",
        "\x1b[1ma  1 task\x1b[0m",
        "  a/b",
        "  \x1b[36mdocker ps\x1b[0m",
        "[\x1b[2m31\x1b[0mm \x1b[36m\\x1b[2J\x1b[0m",
    ]


@pytest.mark.parametrize("columns", [24, 40, 80])
def test_lines_fit_the_terminal(columns: int):
    note = "a reason with quite a few words in it that goes on"
    with terminal(columns, {"NO_COLOR": "1"}) as (seen, console):
        console.out.row(GOOD, "suite/task", "1/4", " 4m 12s", " $0.031", note=note)
        console.out.lines(["Heading of some length for a line", f"  {note}"])
    lines = seen.text.splitlines()
    assert max(map(cells, lines)) <= columns
    assert " ".join(seen.text.split()).count(note) == 2


def test_a_reader_that_left_is_no_error():
    class Gone(io.StringIO):
        def __init__(self, code: int):
            super().__init__()
            self.code: int = code

        @override
        def flush(self):
            raise OSError(self.code, "gone")

    for code in (errno.EPIPE, errno.EIO):
        read_output(Gone(code), {}).line("text")
    with pytest.raises(OSError, match="gone"):
        read_output(Gone(errno.ENOSPC), {}).line("text")


def test_amounts():
    assert [dollars(usd) for usd in (0, 0.00001, 0.0024, 0.031, 0.118, 6, 1234.5)] == [
        "$0", "<$0.0001", "$0.0024", "$0.031", "$0.118", "$6.00", "$1,234.50",
    ]  # fmt: skip
    assert [span(seconds) for seconds in (0, 2.5, 59, 60, 125, 252, 3600, 3725, 43200)] == [
        "0s", "2.5s", "59s", "1m", "2m 05s", "4m 12s", "1h", "1h 02m", "12h",
    ]  # fmt: skip
    assert (counted(1, "run"), counted(2, "run"), counted(0, "run")) == ("1 run", "2 runs", "0 runs")
