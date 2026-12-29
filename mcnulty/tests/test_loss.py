"""What happens when a call kills or blocks the interpreter, with real interpreters."""

import json
import os
import signal
import socket
from pathlib import Path
from time import monotonic, sleep

import pytest

from mcnulty import agent, worker
from mcnulty.agent import Worker
from mcnulty.kernel import linux
from mcnulty.kernel.capture import OUTPUT_BYTES
from mcnulty.limits import Limits
from mcnulty.model import StopReason
from mcnulty.report import prepare
from mcnulty.tool import Script
from mcnulty.worker import Cause, Loss, session
from tests.responses import CALL, MESSAGE, MODEL, USAGE, OpenAIRequest, client_for

KILL = "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
GARBAGE = """import os
for number in range(200, 300):
    try: os.write(number, b'junk\\n')
    except OSError: pass"""
DONE: dict[str, object] = {"output": [MESSAGE]}


@pytest.fixture
def workspace(tmp_path: Path):
    return (tmp_path / "workspace").resolve()


def call(run: Worker, code: str, timeout: int | None = 20):
    return run(Script(code=code, timeout=timeout))


def after(workspace: Path, number: int):
    """What the model reads after the cause."""
    return (
        f"The next call runs in a fresh interpreter in {workspace}. Variables, imports, functions, open "
        "sessions and jobs are gone, and the processes that the old one started were stopped.\n"
        f"Files are still there. The code of each call is in {workspace}/calls, this one in {number:04d}.py, "
        "so you can run again what you still need.\n"
    )


@pytest.mark.parametrize(
    ("code", "loss"),
    [
        (KILL, Loss(Cause.SIGNAL, "The interpreter was killed by SIGKILL.")),
        ("import os; os.abort()", Loss(Cause.SIGNAL, "The interpreter was killed by SIGABRT.")),
        ("import os; os._exit(0)", Loss(Cause.EXIT, "The interpreter exited with status 0.")),
        (
            GARBAGE,
            Loss(Cause.BAD_REPLY, "The interpreter's reply could not be read, so it was stopped."),
        ),
        (
            "import os, time; os.closerange(200, 300); time.sleep(20)",
            Loss(Cause.BAD_REPLY, "The interpreter closed its connection to McNulty, so it was stopped."),
        ),
    ],
    ids=["killed", "aborted", "exited", "garbage", "closed"],
)
def test_a_loss_is_a_failed_call_and_the_next_one_works(workspace: Path, code: str, loss: Loss):
    with session(workspace) as run:
        _ = call(run, "value = 1; import os; os.chdir('/'); open(os.devnull)")
        lost = call(run, f"print('before', flush=True); import time; time.sleep(0.3)\n{code}")
        assert lost.loss == loss
        assert (lost.call, lost.exit_code, lost.whole, lost.names, lost.jobs) == (2, 1, False, "", "")
        cause = f"{loss.detail} The output above may be incomplete.\n"
        assert lost.message == f"[call 2, exit 1]\nbefore\n{cause}{after(workspace, 2)}"
        fresh = call(run, "import os; print(os.getcwd(), 'value' in globals())")
        assert fresh.message == f"[call 3]\n{workspace} False\n"


def test_memory_is_named_only_when_linux_recorded_a_kill(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    events = tmp_path / "memory.events"
    _ = events.write_text("oom 3\noom_kill 3\noom_group_kill 0\n", "utf-8")
    monkeypatch.setattr(linux, "MEMORY_EVENTS", events)
    record = "open({!r}, 'w').write('oom 9\\noom_kill {}\\n')\n"
    with session(workspace) as run:
        lost = call(run, record.format(str(events), 4) + KILL)
        assert lost.loss == Loss(
            Cause.MEMORY,
            "The interpreter was killed by SIGKILL. During this call, Linux killed 1 process in this "
            + "container because memory ran out, so the interpreter was probably that process.",
        )
        # Only a child was killed: the interpreter ended by itself.
        lost = call(run, record.format(str(events), 5) + "import os; os._exit(5)")
        assert lost.loss == Loss(Cause.EXIT, "The interpreter exited with status 5.")
        # That kill belongs to the earlier call.
        lost = call(run, KILL)
        assert lost.loss == Loss(Cause.SIGNAL, "The interpreter was killed by SIGKILL.")


def test_an_interpreter_lost_between_calls_did_not_run_the_call(workspace: Path):
    with session(workspace) as run:
        pid = int(call(run, "import os; os.getpid()").output)
        os.kill(pid, signal.SIGKILL)
        sleep(0.5)
        lost = call(run, "open('ran', 'w')")
        cause = (
            "The interpreter was killed by SIGKILL. It had ended before this call, so the code did not run."
        )
        assert lost.message == f"[call 2, exit 1]\n{cause}\n{after(workspace, 2)}"
        assert not (workspace / "ran").exists()
        assert (workspace / "calls/0002.py").read_text("utf-8") == "open('ran', 'w')"
        assert (workspace / "calls/0002.out").read_bytes() == b""


def test_saved_output_of_a_lost_call_is_shown_like_other_output(workspace: Path):
    with session(workspace) as run:
        code = f"print('a' * {OUTPUT_BYTES} + 'end', flush=True); import time; time.sleep(0.5)\n{KILL}"
        lost = call(run, code)
        file = workspace / "calls/0001.out"
        assert file.read_bytes() == b"a" * OUTPUT_BYTES + b"end\n"
        half = OUTPUT_BYTES // 2
        shown = f"{'a' * half}\n[… 4 bytes cut; the saved output is {file} …]\n{'a' * (half - 4)}end\n"
        assert lost.output.startswith(shown + "The interpreter was killed")
        assert lost.truncated
        silent = call(run, KILL)
        assert "The interpreter was killed by SIGKILL. No output of this call was saved.\n" in silent.output


@pytest.mark.parametrize("make", ["os.symlink('../secret', name)", "os.mkfifo(name)", "os.mkdir(name)"])
def test_the_output_file_leads_nowhere_else(workspace: Path, make: str):
    """McNulty reads the file, and it can read more than model code, such as its own environment."""
    with session(workspace) as run:
        _ = (workspace / "secret").write_text("key", "utf-8")
        lost = call(run, f"import os; name = 'calls/0001.out'; os.unlink(name); {make}; os._exit(1)")
        assert "No output of this call was saved." in lost.output
        assert "key" not in lost.message


def test_numbers_go_on_and_no_earlier_file_changes(workspace: Path):
    with session(workspace) as run:
        _ = call(run, "a = bg('echo one'); b = bg('echo two'); wait()")
        # The reply knows about these two, and only the folder about the third.
        _ = call(run, "import shutil; shutil.rmtree('bg'); print('kept')")
        lost = call(run, "bg('echo three; sleep 30'); import time; time.sleep(0.5); import os; os._exit(1)")
        assert (lost.call, lost.jobs) == (3, "")
        shown = call(
            run, "job = bg('echo four'); job.wait(); job.number, len(bg.jobs), __import__('sys').argv[1:]"
        )
        assert (shown.call, shown.output) == (4, "(4, 1, [])\n")
        # Without any log, the last reply still counts.
        _ = call(run, "shutil = __import__('shutil'); shutil.rmtree('bg')")
        _ = call(run, KILL)
        assert call(run, "bg('true').number").output == "5\n"
    assert (workspace / "calls/0002.out").read_bytes() == b"kept\n"
    assert sorted(file.name for file in (workspace / "calls").glob("*.py")) == [
        f"000{number}.py" for number in range(1, 8)
    ]


def gone(pid: int):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


@pytest.mark.parametrize("end", ["os._exit(1)", "blocked()"], ids=["dead", "blocked"])
def test_nothing_of_the_lost_interpreter_is_left(workspace: Path, monkeypatch: pytest.MonkeyPatch, end: str):
    """Its port is free and its processes are stopped. On Linux, `test_runtime` also checks orphans in a
    session of their own."""
    monkeypatch.setattr(worker, "GRACE_SECONDS", 1)
    code = f"""import os, socket, subprocess, time
def blocked():
    while True:
        try: time.sleep(20)
        except BaseException: pass
server = socket.create_server(('127.0.0.1', 0))
os.set_inheritable(server.fileno(), True)
child = subprocess.Popen(['sleep', '60'], close_fds=False)
open('left', 'w').write(f'{{child.pid}} {{server.getsockname()[1]}}')
{end}"""
    with session(workspace) as run:
        assert call(run, code, 1).loss
        child, port = map(int, (workspace / "left").read_text("utf-8").split())
        deadline = monotonic() + 5
        while not gone(child):
            assert monotonic() < deadline
            sleep(0.05)
        socket.create_server(("127.0.0.1", port)).close()


def test_a_deleted_workspace_is_made_again(workspace: Path):
    with session(workspace) as run:
        assert call(run, "import os, shutil; shutil.rmtree(os.getcwd()); os._exit(1)").loss
        assert call(run, "print(6 * 7)").output == "42\n"


def test_no_new_interpreter_ends_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    prepare(tmp_path)
    with client_for(turn(KILL)) as respond, session(tmp_path / "workspace") as run:
        monkeypatch.setattr(worker, "KERNEL", tmp_path / "missing.py")
        reason = agent.run(respond, MODEL, "test", tmp_path, Limits(), run, 10_000)
    assert reason is StopReason.INTERPRETER_LOST
    [row] = results(tmp_path)
    assert row["loss"] == {"cause": "signal", "detail": "The interpreter was killed by SIGKILL."}
    failed = "No new interpreter could start: it exited with status 2."
    assert row["output"] == f"The interpreter was killed by SIGKILL. {failed}"


def turn(code: str, tokens: int = 100) -> dict[str, object]:
    arguments = json.dumps({"code": code, "timeout": 20})
    return {"output": [CALL | {"arguments": arguments}], "usage": USAGE | {"input_tokens": tokens}}


def results(out: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = [
        json.loads(row) for row in (out / "trace.jsonl").read_text("utf-8").splitlines()
    ]
    return [row for row in rows if row["event"] == "tool_result"]


def work(out: Path, *turns: dict[str, object], limits: Limits | None = None, compact_at: int = 10_000):
    prepare(out)
    sent: list[OpenAIRequest] = []
    with client_for(*turns, sent=sent) as respond, session(out / "workspace") as run:
        reason = agent.run(respond, MODEL, "find it", out, limits or Limits(), run, compact_at)
    return reason, sent


def test_the_third_loss_in_a_row_ends_the_run(tmp_path: Path):
    # A call that fails is still an answer of the interpreter.
    turns = [turn(KILL), turn(KILL), turn("1 / 0"), turn(KILL), turn(KILL), turn("import os; os._exit(3)")]
    reason, sent = work(tmp_path, *turns)
    assert (reason, len(sent)) == (StopReason.INTERPRETER_LOST, 6)
    assert sent[1].input[-1]["content"] == "Used 1 of 200 turns."
    rows = results(tmp_path)
    assert [row.get("loss") for row in rows] == [
        *[{"cause": "signal", "detail": "The interpreter was killed by SIGKILL."}] * 2,
        None,
        *[{"cause": "signal", "detail": "The interpreter was killed by SIGKILL."}] * 2,
        {"cause": "exit", "detail": "The interpreter exited with status 3."},
    ]
    assert (tmp_path / "stop_reason.txt").read_text("utf-8") == "interpreter_lost\n"


def test_a_loss_costs_no_extra_turn(tmp_path: Path):
    reason, sent = work(tmp_path, turn(KILL), turn("print(1)"), limits=Limits(turns=2))
    assert (reason, len(sent)) == (StopReason.TURN_LIMIT, 2)


COMPACT: dict[str, object] = {
    "output": [CALL | {"name": "compact", "arguments": json.dumps({"notes": "Go on.", "keep": []})}]
}


@pytest.mark.parametrize("lost", [2, 5])
def test_a_shortened_context_describes_the_new_interpreter(tmp_path: Path, lost: int):
    codes = ["def old(): pass\njob = bg('sleep 30')", *["pass"] * 4]
    codes[lost - 1] = KILL
    codes.append("def new(): pass")
    turns = (*map(turn, codes[:-1]), turn(codes[-1], 90_000), COMPACT, turn("print(new())"), DONE)
    reason, sent = work(tmp_path, *turns)
    assert reason is StopReason.COMPLETED
    shortened = str(sent[7].input[-1]["content"])
    assert "dir() lists all. functions: new()\n" in shortened
    assert "Jobs, which bg.jobs finds" not in shortened
    assert (
        f"The interpreter was lost in call {lost}, so names and jobs from calls up to {lost} are gone."
        in shortened
    )


def test_a_loss_after_the_context_was_shortened(tmp_path: Path):
    turns = (
        *[turn("x = 1")] * 4,
        turn("x = 2", 90_000),
        COMPACT,
        turn(KILL),
        turn("print('x' in globals())"),
        DONE,
    )
    reason, sent = work(tmp_path, *turns)
    assert reason is StopReason.COMPLETED
    assert "The interpreter was lost" not in str(sent[6].input[-1]["content"])
    assert str(sent[7].input[0]["output"]).startswith(
        "[call 6, exit 1]\nThe interpreter was killed by SIGKILL."
    )
    assert sent[8].input[0]["output"] == "[call 7]\nFalse\n"
