import io
import logging
import os
import re
from pathlib import Path
from threading import Event as Signal
from typing import override

import pytest
from fake_docker import FakeDocker
from saved import saved
from screens import screen, terminal
from tasks import installation

from bench.cli import run_command
from bench.contract import CANCELLED_EXIT
from bench.saved.attempts import Charges, Result
from bench.saved.batches import Batch
from bench.terminal import progress
from bench.terminal.output import cells, read_console
from bench.terminal.progress import (
    AttemptEnded,
    AttemptStarted,
    BatchEnded,
    BatchStarted,
    Phase,
    Remark,
    Show,
    Spent,
    View,
    Working,
    advance,
    displayed,
    live_rows,
)
from bench.verdicts import Status

FOLDER = Path.home() / "made-up/runs/20261229-160000-000000"
BATCH = Batch("agent", (), 50, 3600, 2, "Shorter \x1b[2Jprompt")
RESULTS = (
    saved("s/first", Status.PASS, 1, usd=0.031, seconds=252, reason="flag found"),
    saved("s/second-task", Status.FAIL, 1, usd=0.25, lost_usd=0.2, seconds=1120, reason="flag not found"),
    saved("s/first", Status.ERROR, 2, seconds=9, exit_code=1, reason="harness exited with code 1"),
    saved("s/second-task", Status.CANCELLED, 2, usd=0, seconds=70, reason="cancelled"),
)
STARTED = BatchStarted(FOLDER, BATCH, tuple(row.planned for row in RESULTS))


def play(show: Show, results: tuple[Result, ...] = RESULTS, left: int = 2):
    show(STARTED)
    show(Working("setup", "building"))
    for result in results:
        show(AttemptStarted(result.planned))
        show(Phase.RUNNING)
        show(Spent(3, Charges(0.01)))
        logging.getLogger("bench.made_up").warning("something \x1b[2J odd")
        show(AttemptEnded(result))
    show(BatchEnded(results, left))


def piped():
    out, err = io.StringIO(), io.StringIO()
    return out, err, read_console(out, err, {})


def test_a_pipe_gets_plain_lines():
    out, err, console = piped()
    with displayed(console) as show:
        play(show)
    assert re.sub(r"attempts in \d+s", "attempts in 0s", out.getvalue()).splitlines() == [
        "solved    s/first        1/2   4m 12s   $0.031",
        "failed    s/second-task  1/2  18m 40s  at most $0.250  flag not found",
        "error     s/first        2/2       9s  cost unknown  harness exited with code 1",
        "cancelled s/second-task  2/2   1m 10s       $0",
        "",
        "s: 50.0 ± 50.0% solved (SE across tasks), 2 tasks, 2 runs, 2 runs not scored",
        "Ran 4 attempts in 0s for at most $0.281 and 1 unknown",
        "Results in ~/made-up/runs/20261229-160000-000000",
    ]
    lines = err.getvalue().splitlines()
    assert lines[:4] == [
        r"Shorter \x1b[2Jprompt",
        "4 attempts, 2 tasks × 2 rounds, at most $2.00 and 4h",  # noqa: RUF001
        "~/made-up/runs/20261229-160000-000000",
        "",
    ]
    assert lines[4:6] == ["started   s/first        1/2", r"warning   something \x1b[2J odd"]
    assert lines[-2:] == [
        "Run the 2 attempts without an outcome",
        "  uv run bench continue ~/made-up/runs/20261229-160000-000000",
    ]


@pytest.mark.parametrize("columns", [30, 80, 120])
@pytest.mark.parametrize("environ", [{}, {"NO_COLOR": "1"}])
def test_a_terminal_keeps_only_whole_lines(columns: int, environ: dict[str, str]):
    with terminal(columns, environ) as (seen, console), displayed(console) as show:
        play(show)
    shown = screen(seen.text.replace("\r\n", "\n\r").replace("\n", "\n\r"))
    text = " ".join(" ".join(shown).split())
    assert ("\x1b[3" in seen.text) == (not environ)
    assert text.count("! warning something") == 4
    assert "✓ solved" in text
    assert not any(word in text for word in ("setup", "running", "turn 3", " of 4 ·"))
    # A command stays in one piece, so that it can be copied.
    folder = str(FOLDER).replace(str(Path.home()), "~")
    assert all(cells(line) <= columns for line in shown if folder not in line)
    if columns == 80:
        assert "  ✗ failed    s/second-task  1/2  18m 40s  at most $0.250  flag not found" in shown


def test_the_running_attempt_shows_time_turns_and_cost():
    view = View()
    first, second = RESULTS[0].planned, RESULTS[1].planned
    view = advance(view, STARTED, 0)
    view = advance(view, Working("setup", "building"), 0)
    assert live_rows(view, 65.2) == [("  ⠹ setup    ", " building  1m 05s")]
    view = advance(view, AttemptStarted(first), 70)
    assert "setup" in live_rows(view, 70)[0][0]
    view = advance(view, AttemptEnded(RESULTS[0]), 320)
    view = advance(advance(view, AttemptStarted(second), 320), Phase.RUNNING, 330)
    view = advance(view, Spent(23, Charges(0.012)), 400)
    rows = ["".join(row) for row in live_rows(view, 445.2)]
    assert rows == [
        "  ⠹ running   s/second-task  1/2   2m 05s   $0.012  turn 23",
        "",
        "  1 of 4 · 7m 25s · $0.043",
    ]
    for charges, cost, total in (
        (None, "cost unknown", "$0.031 and 1 unknown"),
        (Charges(0.5, 0.1), "at most $0.500", "at most $0.531"),
    ):
        row, _, totals = ["".join(row) for row in live_rows(advance(view, Spent(24, charges), 450), 451)]
        assert f"  {cost}  turn 24" in row
        assert totals.endswith(total)


def test_updates_are_drawn_and_removed():
    with terminal(80, {"NO_COLOR": "1"}) as (seen, console), displayed(console) as show:
        show(STARTED)
        show(AttemptStarted(RESULTS[0].planned))
        show(Spent(7, Charges(0.0123)))
        seen.wait_for("turn 7")
        show(Remark("a warning"))
    assert "0 of 4" in seen.text
    assert screen(seen.text.replace("\n", "\n\r"))[-2:] == ["a warning", ""]


def test_a_warning_continues_below_its_first_word():
    with terminal(40, {}) as (seen, console), displayed(console):
        logging.getLogger("bench.made_up").warning("Cannot read the timeline in %s: damaged", FOLDER)
        logging.getLogger("bench.made_up").error("no")
    assert "\x1b[33m  ! warning\x1b[0m" in seen.text
    assert "\x1b[31m  ✗ error\x1b[0m" in seen.text
    assert screen(seen.text.replace("\n", "\n\r")) == [
        "  ! warning   Cannot read the timeline",
        "              in",
        "              ~/made-up/runs/20261229-160000-000000:",
        "              damaged",
        "  ✗ error     no",
        "",
    ]


def test_a_blocked_or_broken_display_never_holds_up_the_work(monkeypatch: pytest.MonkeyPatch):
    freed = Signal()

    class Blocked(io.StringIO):
        @override
        def write(self, text: str):
            assert freed.wait(20)
            return super().write(text)

    err = Blocked()
    with displayed(read_console(err, err, {})) as show:
        # Returns although nothing can be written.
        play(show)
        assert not err.getvalue()
        freed.set()
    assert "Ran 4 attempts" in err.getvalue()

    def wrong(*_args: object):
        raise RuntimeError

    monkeypatch.setattr(progress, "live_rows", wrong)
    with terminal(80, {}) as (seen, console), displayed(console) as show:
        show(STARTED)
        show(Working("setup", "building"))
        seen.wait_for("Progress could not be shown")
        play(show)
    assert "Ran 4 attempts" in seen.text
    assert seen.text.count("Progress could not be shown") == 1


def test_a_closed_terminal_does_not_end_the_work():
    leader, follower = os.openpty()
    with os.fdopen(follower, "w", encoding="utf-8") as stream:
        console = read_console(stream, stream, {})
        os.close(leader)
        with displayed(console) as show:
            play(show)


def test_log_messages_go_back_to_their_handler():
    out, err, console = piped()
    handler = logging.StreamHandler(err)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        with displayed(console):
            assert handler not in root.handlers
        assert handler in root.handlers
    finally:
        root.removeHandler(handler)
    assert not out.getvalue()


ARGV = ["run", "arithmetic", "--image", "fixture", "--repeat", "2"]


def test_a_whole_batch(tmp_path: Path, docker: FakeDocker, capsys: pytest.CaptureFixture[str]):
    docker.output = {"workspace/report.md": "41"}
    assert run_command(ARGV, installation(tmp_path)) == 1
    out, err = capsys.readouterr()
    assert out.count("failed    arithmetic/product") == 2
    assert "arithmetic: 0.0% solved, 1 task, 2 runs" in out
    assert err.splitlines()[:2] == ["fixture", "2 attempts, 1 task × 2 rounds, at most $1.00 and 2h"]  # noqa: RUF001
    assert err.count("started   arithmetic/product") == 2
    assert "uv run bench watch" in err


def test_a_stopped_batch_says_how_to_go_on(
    tmp_path: Path, docker: FakeDocker, capsys: pytest.CaptureFixture[str]
):
    docker.fail("wait harness", KeyboardInterrupt)
    here = installation(tmp_path)
    assert run_command(ARGV, here) == CANCELLED_EXIT
    out, err = capsys.readouterr()
    assert "cancelled arithmetic/product  1/2" in out
    assert "Ran 1 of 2 attempts" in out
    [folder] = here.runs.iterdir()
    assert err.splitlines()[-2:] == [
        "Run the 2 attempts without an outcome",
        f"  uv run bench continue {folder}",
    ]
    assert run_command(["continue", str(folder)], here) == 1
    out, err = capsys.readouterr()
    assert "2 attempts to run, 0 kept, at most $1.00 and 2h" in err
    assert "Ran 2 attempts" in out
