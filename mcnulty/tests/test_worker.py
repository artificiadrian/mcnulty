import os
import shutil
import signal
import subprocess
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest

from mcnulty import worker as worker_module
from mcnulty.kernel import CAPTURE_BYTES, OUTPUT_BYTES, STATE_CHARACTERS
from mcnulty.worker import Execution, Script, SessionError, session


def test_clipping_preserves_later_writes(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        result = worker(
            Script(
                timeout=None,
                code=f"print('x' * {OUTPUT_BYTES - 1} + '€' * 500000); open('done', 'w').write('ok')",
            )
        )
        assert result.truncated
        assert result.output.endswith("�")
        assert result.exit_code == 0
        assert result.full is not None
        assert result.full.read_bytes() == ("x" * (OUTPUT_BYTES - 1) + "€" * 500000 + "\n").encode()
        assert f"full output is {result.full}" in result.message
        kept = worker(Script(timeout=None, code=f"print('y' * {OUTPUT_BYTES + 1})"))
        assert kept.full is not None
        assert kept.full.read_bytes() == b"y" * (OUTPUT_BYTES + 1) + b"\n"
        assert f"full output is {kept.full}" in kept.message
        assert worker(Script(timeout=None, code="print(open('done').read())")).output == "ok\n"
    assert (tmp_path / "workspace/done").read_text(encoding="utf-8") == "ok"


def test_every_output_is_saved(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        short = worker(Script(timeout=None, code="print('short')"))
        silent = worker(Script(timeout=None, code="x = 1"))
    assert (short.full, short.truncated) == (None, False)
    assert "calls/" not in short.message + silent.message
    assert (tmp_path / "workspace/calls/0001.out").read_bytes() == b"short\n"
    assert (tmp_path / "workspace/calls/0002.out").read_bytes() == b""


def test_each_reply_lists_the_names_the_interpreter_holds(tmp_path: Path):
    code = "import json\npages = [1, 2]\ndef parse(): pass\nclass Form: pass\nlimit = 3\n_hidden = 1"
    with session(tmp_path / "workspace") as worker:
        assert worker(Script(timeout=None, code="print('none yet')")).message == "none yet\n"
        result = worker(Script(timeout=None, code=code))
        later = worker(Script(timeout=None, code="pass"))
    state = "defined: pages (list of 2), parse(), Form (class), limit (int); imported: json"
    assert result.message == f"\n[{state}]"
    assert later.state == state


def test_the_name_list_keeps_the_newest_names(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        result = worker(Script(timeout=None, code="for i in range(300): globals()[f'n{i:03d}'] = i\ndel i"))
    earlier, _, rest = result.state.removeprefix("defined: ").partition(" earlier, ")
    names = rest.split(", ")
    assert int(earlier) + len(names) == 300
    assert names[-1] == "n299 (int)"
    assert len(rest) <= STATE_CHARACTERS


def test_file_survives_timeout(tmp_path: Path):
    directory = tmp_path / "workspace"

    def run():
        with session(directory) as worker:
            result = worker(Script(timeout=None, code="open('partial', 'w').write('saved')"))
            assert result.exit_code == 0
            raise TimeoutError

    with pytest.raises(TimeoutError):
        run()
    assert (directory / "partial").read_text(encoding="utf-8") == "saved"


def test_session(tmp_path: Path):
    with session(tmp_path / "first/workspace") as worker:
        first = """from pathlib import Path
import os
Path('factors.txt').write_text('6\\n7\\n')
print(os.getcwd())"""
        assert (
            worker(Script(timeout=None, code=first)).output == f"{(tmp_path / 'first/workspace').resolve()}\n"
        )
        second = """a, b = map(int, Path('factors.txt').read_text().split())
print(a * b)"""
        assert worker(Script(timeout=None, code=second)).output == "42\n"
        assert (
            "ZeroDivisionError" in worker(Script(timeout=None, code="f = open('factors.txt'); 1/0")).message
        )
        assert worker(Script(timeout=None, code="print(f.read().strip()); f.close()")).output == "6\n7\n"
        assert "SyntaxError" in worker(Script(timeout=None, code="for")).message
        assert worker(Script(timeout=None, code="os.chdir('/'); print(a)")).output == "6\n"
        assert worker(Script(timeout=None, code="print(os.getcwd())")).output == "/\n"
    with session(tmp_path / "second/workspace") as worker:
        assert "NameError" in worker(Script(timeout=None, code="print(a)")).message


def test_output_channels(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        code = """import os, subprocess
print('one')
os.write(2, b'two\\n')
subprocess.run(['sh', '-c', 'echo three; echo four >&2'])
print('five', end='')"""
        assert worker(Script(timeout=None, code=code)).output == "one\ntwo\nthree\nfour\nfive"
        assert "EOFError" in worker(Script(timeout=None, code="input()")).message
        assert worker(Script(timeout=None, code="print(6)")).output == "6\n"
        background = "p = subprocess.Popen(['sh', '-c', 'echo seven; sleep 60; echo late'])"
        assert worker(Script(timeout=None, code=background)).output == "seven\n"
        assert worker(Script(timeout=None, code="print(8); p.kill(); p.wait()")).output == "8\n"


def test_interpreter_exit(tmp_path: Path):
    directory = tmp_path / "workspace"
    with session(directory) as worker, pytest.raises(SessionError, match="interpreter"):
        _ = worker(Script(timeout=None, code="import os; open('partial', 'w').write('ok'); os._exit(5)"))
    assert (directory / "partial").read_text(encoding="utf-8") == "ok"


def running(pid: int):
    ps = shutil.which("ps")
    assert ps is not None
    completed = subprocess.run(
        [ps, "-p", str(pid), "-o", "stat="], capture_output=True, text=True, check=False
    )
    stat = completed.stdout.strip()
    return bool(stat) and not stat.startswith("Z")


def test_timeout_stops_children_and_keeps_earlier_ones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A timed-out call stops processes it started. A process an earlier call left running stays."""
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 1)
    directory = tmp_path / "workspace"
    earlier = 0
    try:
        with session(directory) as worker:
            first = """import subprocess
child = subprocess.Popen(["sleep", "30"])
open("earlier", "w").write(str(child.pid))
"""
            assert worker(Script(timeout=None, code=first)).exit_code == 0
            earlier = int((directory / "earlier").read_text(encoding="utf-8"))
            assert running(earlier)
            second = """import subprocess, time
child = subprocess.Popen(["sleep", "30"])
open("later", "w").write(str(child.pid))
time.sleep(20)
"""
            result = worker(Script(timeout=None, code=second))
            later = int((directory / "later").read_text(encoding="utf-8"))
            assert "Processes started by this call were stopped, except bg jobs." in result.output
            assert running(earlier)
            assert not running(later)
    finally:
        if earlier:
            with suppress(ProcessLookupError):
                os.kill(earlier, signal.SIGKILL)


def test_call_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The kernel stops a long call itself and the session continues with its earlier names."""
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 1)
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        code = """value = 6
open('partial', 'w').write('ok')
import time
try:
    time.sleep(20)
except Exception:
    pass"""
        result = worker(Script(timeout=None, code=code))
        assert result.exit_code == 1
        assert "stopped after 1 seconds" in result.output
        assert worker(Script(timeout=None, code="print(value * 7)")).output == "42\n"
    assert (directory / "partial").read_text(encoding="utf-8") == "ok"


def test_call_that_ignores_the_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 1)
    monkeypatch.setattr(worker_module, "GRACE_SECONDS", 1)
    code = """import time
while True:
    try:
        time.sleep(20)
    except BaseException:
        pass"""
    with session(tmp_path / "workspace") as worker, pytest.raises(SessionError, match="did not stop"):
        _ = worker(Script(timeout=None, code=code))


def test_machine_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Model code runs on the first python3 on PATH with the controller's environment."""
    monkeypatch.setenv("MCNULTY_TEST", "inherited")
    with session(tmp_path / "workspace") as worker:
        code = "import os, shutil, sys; print(os.environ['MCNULTY_TEST'], sys.executable)"
        result = worker(Script(timeout=None, code=code))
    assert result.output == f"inherited {shutil.which('python3')}\n"


def test_traceback_shows_only_model_code(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        result = worker(Script(timeout=None, code="def divide():\n    return 1 / 0\ndivide()"))
    assert result.output.startswith("Traceback (most recent call last):\n")
    assert 'File "<call>", line 3' in result.output
    assert "ZeroDivisionError" in result.output
    assert "exec(" not in result.output
    assert "kernel" not in result.output


def test_call_sets_its_own_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 1)
    with session(tmp_path / "workspace") as worker:
        longer = Script(code="import time; time.sleep(2); print('done')", timeout=5)
        assert worker(longer).output == "done\n"
        shorter = worker(Script(code="time.sleep(5)", timeout=1))
        assert "stopped after 1 seconds" in shorter.output


def call(worker: Callable[[Script], Execution], code: str, timeout: int | None = None):
    return worker(Script(code=code, timeout=timeout))


def test_sh_returns_streams_and_status_apart_from_the_call(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        result = call(worker, "r = sh('echo out; echo err >&2; exit 7')")
        assert result.output == "out\nerr\n[sh exit 7]\n"
        assert result.exit_code == 0
        assert "r (Result)" in result.state
        assert (
            call(worker, "print(repr(r.stdout), repr(r.stderr), r.returncode)").output
            == "'out\\n' 'err\\n' 7\n"
        )
        assert call(worker, "q = sh('echo quiet; exit 2', echo=False); print(q.returncode)").output == "2\n"


def test_helpers_stay_out_of_the_name_list_until_rebound(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        assert call(worker, "x = 1").state == "defined: x (int)"
        assert call(worker, "sh = print").state == "defined: sh(), x (int)"


def test_sh_follows_python_but_its_own_changes_end_with_it(tmp_path: Path):
    """sh() starts in Python's current directory and environment. A cd or export inside one shell is gone in
    the next, and changes nothing in Python."""
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        assert call(worker, "sh('cd /; export MARK=set; pwd')").output == "/\n"
        back = call(worker, """sh('pwd; echo "mark=${MARK:-unset}"'); import os; print(os.getcwd())""")
        root = directory.resolve()
        assert back.output == f"{root}\nmark=unset\n{root}\n"
        moved = call(
            worker, "os.mkdir('sub'); os.chdir('sub'); os.environ['MARK'] = 'py'; sh('pwd; echo $MARK')"
        )
        assert moved.output == f"{root / 'sub'}\npy\n"
        assert call(worker, "print(WORKSPACE)").output == f"{root}\n"
        _ = call(worker, "print('in calls')")
    # Saved output stays under the workspace after a directory change.
    assert (directory / "calls/0005.out").read_bytes() == b"in calls\n"
    assert not (directory / "sub/calls").exists()


def test_sh_reads_closed_stdin(tmp_path: Path):
    """An interactive program gets end of input at once instead of hanging the call."""
    with session(tmp_path / "workspace") as worker:
        result = call(worker, """sh('if read -r line; then echo "got"; else echo "eof"; fi')""")
    assert result.output == "eof\n"


def test_sh_output_over_the_cap_is_saved_and_named(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        result = call(worker, f"r = sh(\"printf 'y%.0s' $(seq {OUTPUT_BYTES + 1})\")")
        assert len(call(worker, "print(len(r.stdout))").output) > 0
    assert result.truncated
    assert result.full is not None
    assert result.full.read_bytes() == b"y" * (OUTPUT_BYTES + 1)
    assert f"full output is {result.full}" in result.message


def test_sh_keeps_bounded_streams(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        code = f"r = sh('head -c {CAPTURE_BYTES + 10} /dev/zero', echo=False); print(len(r.stdout))"
        result = call(worker, code)
    assert result.output == f"[sh kept the first {CAPTURE_BYTES} bytes of each stream]\n{CAPTURE_BYTES}\n"


def test_sh_timeout_stops_its_command_and_the_call_goes_on(tmp_path: Path):
    """The helper's own timeout stops the command and everything it started, even a child that ignores
    TERM, and the call continues."""
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        code = "r = sh(\"trap '' TERM; sleep 30 & echo $! > child; wait\", timeout=1); print(r.returncode)"
        result = call(worker, code)
    child = int((directory / "child").read_text(encoding="utf-8"))
    assert result.output == f"[sh stopped after 1 seconds]\n{-signal.SIGKILL}\n"
    assert result.exit_code == 0
    assert not running(child)


def test_call_timeout_wins_over_a_longer_sh_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 1)
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        _ = call(worker, "kept = 6")
        result = call(worker, "sh('sleep 30 & echo $! > child; wait', timeout=60)")
        assert "stopped after 1 seconds" in result.output
        assert result.exit_code == 1
        assert call(worker, "print(kept * 7)").output == "42\n"
    assert not running(int((directory / "child").read_text(encoding="utf-8")))


def test_bg_outlives_calls_and_timeouts_and_stops_with_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 1)
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        started = call(
            worker, "p = bg('echo first; echo oops >&2; sleep 0.2; sleep 60 & echo $! > child; wait')"
        )
        assert started.output.startswith("<bg 1, pid ")
        assert "running" in started.output
        _ = call(worker, "import time; time.sleep(0.5)")
        read = call(worker, "r = p.read(); print(repr(r.stdout), repr(r.stderr), r.returncode)")
        assert read.output == "'first\\n' 'oops\\n' None\n"
        # A later call times out while the background process starts nothing new; it survives.
        assert "stopped after 1 seconds" in call(worker, "time.sleep(20)").output
        child = int((directory / "child").read_text(encoding="utf-8"))
        assert running(child)
        assert call(worker, "print(p.poll(), repr(p.read().stdout))").output == "None ''\n"
        assert call(worker, "print(p.wait(0.1))").output == "None\n"
        assert (directory / "bg/0001.out").read_bytes() == b"first\n"
    assert not running(child)


def test_bg_kill_and_exit_status(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        _ = call(worker, "done = bg('exit 4'); slow = bg('sleep 60')")
        assert call(worker, "print(done.wait(10), slow.kill())").output == f"4 {-signal.SIGKILL}\n"
        assert "exit 4" in call(worker, "print(done)").output


def test_parsers(tmp_path: Path):
    page = (
        "<a href='/a'>a</a><form action='/login' method='POST'><input name='user' value='x'>"
        "<input name='pass'><button name='go' value='1'></button></form><script src='/app.js'></script>"
    )
    with session(tmp_path / "workspace") as worker:
        _ = call(worker, f"page = {page!r}")
        assert call(worker, "print(links(page))").output == "['/a', '/login', '/app.js']\n"
        found = call(worker, "print(forms(page))").output
        assert (
            found
            == "[{'action': '/login', 'method': 'post', 'fields': {'user': 'x', 'pass': '', 'go': '1'}}]\n"
        )
        assert (
            call(worker, "print(as_json(sh('echo [1, 2]', echo=False)), as_json(b'{}'))").output
            == "[1, 2] {}\n"
        )


def test_http_is_one_client_made_on_first_use(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        assert call(worker, "print(http)").output == "<http: a shared httpx.Client that keeps cookies>\n"
        code = (
            "http.cookies.set('session', 'abc'); print(type(http.client).__name__, http.cookies['session'])"
        )
        assert call(worker, code).output == "Client abc\n"


def test_timeout_ends_threads_waiting_on_children(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Threads blocked on their children return once the timeout stops those children, so the call ends."""
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 2)
    monkeypatch.setattr(worker_module, "GRACE_SECONDS", 5)
    code = """from concurrent.futures import ThreadPoolExecutor
with ThreadPoolExecutor(4) as pool:
    list(pool.map(lambda _: sh('sleep 60', echo=False), range(4)))"""
    with session(tmp_path / "workspace") as worker:
        assert "stopped after 2 seconds" in call(worker, code).output
        assert call(worker, "print(6 * 7)").output == "42\n"


def test_timeout_outside_the_model_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A timeout while the kernel reports an exit is caught like any other."""
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 1)
    code = """import time
class Slow:
    def __str__(self):
        time.sleep(5)
        return 'slow'
raise SystemExit(Slow())"""
    with session(tmp_path / "workspace") as worker:
        assert "stopped after 1 seconds" in call(worker, code).output
        assert call(worker, "print(6 * 7)").output == "42\n"


def test_unsaved_output_keeps_the_session(tmp_path: Path):
    """A calls/ folder the model replaced with a file loses only the saved output."""
    with session(tmp_path / "workspace") as worker:
        _ = call(worker, "import shutil; shutil.rmtree('calls'); open('calls', 'w').close()")
        result = call(worker, f"print('y' * {OUTPUT_BYTES + 1})")
        assert result.truncated
        assert result.full is None
        assert "[output truncated]\n" in result.message
        assert call(worker, "print(6 * 7)").output == "42\n"


def test_timeout_spares_children_of_earlier_processes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A process from an earlier call may start a child during a later call. The later timeout spares it."""
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 3)
    directory = tmp_path / "workspace"
    late = 0
    try:
        with session(directory) as worker:
            script = "sleep 1; sleep 30 & echo $! > late; wait"
            _ = call(worker, f"import subprocess\np = subprocess.Popen(['bash', '-c', {script!r}])")
            assert "stopped after 3 seconds" in call(worker, "import time; time.sleep(20)").output
            late = int((directory / "late").read_text(encoding="utf-8"))
            assert running(late)
            assert call(worker, "print(p.poll())").output == "None\n"
    finally:
        if late:
            with suppress(ProcessLookupError):
                os.kill(late, signal.SIGKILL)


def test_session_end_stops_a_spawning_interpreter(tmp_path: Path):
    """The interpreter is frozen before its tree is stopped, so processes it keeps starting cannot escape."""
    directory = tmp_path / "workspace"
    code = """import subprocess, threading, time
def spawn():
    while True:
        child = subprocess.Popen(['sleep', '60'], start_new_session=True)
        with open('spawned', 'a') as log:
            print(child.pid, file=log)
        time.sleep(0.01)
threading.Thread(target=spawn, daemon=True).start()
time.sleep(0.3)"""
    with session(directory) as worker:
        _ = call(worker, code)
    pids = [int(line) for line in (directory / "spawned").read_text(encoding="utf-8").split()]
    assert pids
    assert not [pid for pid in pids if running(pid)]


def test_a_name_that_is_not_a_string(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        _ = call(worker, "globals()[1] = 'one'")
        assert call(worker, "print(6 * 7)").output == "42\n"
