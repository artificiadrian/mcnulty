import os
import shutil
import signal
import subprocess
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest

from mcnulty import worker as worker_module
from mcnulty.kernel import CAPTURE_BYTES, HEAD_BYTES, OUTPUT_BYTES, STATE_CHARACTERS
from mcnulty.worker import Execution, Script, SessionError, session


def test_long_output_keeps_its_start_and_end(tmp_path: Path):
    """A reply keeps the first and last bytes of a long output, so a final print or traceback survives."""
    code = f"print('x' * {OUTPUT_BYTES}); print('€' * 100000); open('done', 'w').write('ok'); print('END')"
    with session(tmp_path / "workspace") as worker:
        result = worker(Script(timeout=None, code=code))
        assert result.truncated
        assert result.exit_code == 0
        assert result.full is not None
        assert result.full.read_bytes() == ("x" * OUTPUT_BYTES + "\n" + "€" * 100000 + "\nEND\n").encode()
        assert result.output.startswith("x" * HEAD_BYTES + "\n[… ")
        assert f"bytes cut; full output is {result.full} …]\n" in result.output
        assert result.output.endswith("€\nEND\n")
        fits = worker(Script(timeout=None, code=f"print('y' * {OUTPUT_BYTES - 1})"))
        assert (fits.truncated, fits.output) == (False, "y" * (OUTPUT_BYTES - 1) + "\n")
        error = worker(Script(timeout=None, code=f"print('z' * {2 * OUTPUT_BYTES}); 1 / 0"))
        assert error.output.endswith("ZeroDivisionError: division by zero\n")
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
        assert worker(Script(timeout=None, code="print('none yet')")).message == "[call 1]\nnone yet\n"
        result = worker(Script(timeout=None, code=code))
        later = worker(Script(timeout=None, code="pass"))
    state = "defined: pages (list of 2), parse(), Form (class), limit (int); imported: json"
    assert result.message == f"[call 2]\n\n[{state}]"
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
        assert worker(Script(timeout=None, code="print(8); p.kill(); p.wait()")).output == "8\n-9\n"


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


def test_a_final_expression_is_shown(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        assert call(worker, "x = 20\nx + 22").output == "42\n"
        assert call(worker, "x = 5").output == ""
        assert call(worker, "None").output == ""
        assert call(worker, "print('a')\n'b'").output == "a\n'b'\n"
        assert call(worker, "_").output == "'b'\n"
        bad = "class Bad:\n    def __repr__(self):\n        raise ValueError('no')\nBad()"
        assert call(worker, bad).output == "<repr failed: ValueError: no>\n"
        hint = call(worker, "async def f():\n    return 1\nf()")
        assert hint.output == "<coroutine f(), not started: await it, or pass it to bg()>\n"


def test_sh_returns_streams_and_status_apart_from_the_call(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        quiet = call(worker, "r = sh('echo out; echo err >&2; exit 7')")
        assert (quiet.output, quiet.exit_code) == ("", 0)
        assert "r (Result)" in quiet.state
        assert call(worker, "r.stdout, r.stderr, r.returncode").output == "('out\\n', 'err\\n', 7)\n"
        assert call(worker, "r").output == "out\nerr\n[sh exit 7]\n"
        assert call(worker, "repr(r)").output == "'<Result exit 7, 4 B stdout, 4 B stderr>'\n"
        assert call(worker, "sh('echo fine')").output == "fine\n"


def test_helpers_are_builtins_that_model_names_only_shadow(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        assert call(worker, "x = 1").state == "defined: x (int)"
        assert call(worker, "sh = print").state == "defined: x (int), sh()"
        assert call(worker, "del sh\nsh('echo back')").output == "back\n"
        assert call(worker, "find_links = find_links('<a href=x>')\nfind_links").output == "['x']\n"
        assert call(worker, "del find_links\nfind_links('<a href=y>')").output == "['y']\n"
        repr_ = "<web: shared httpx client with cookies; waits for each request>\n"
        assert call(worker, "import http.server\nweb").output == repr_


def test_sh_follows_python_but_its_own_changes_end_with_it(tmp_path: Path):
    """sh() starts in Python's current directory and environment. A cd or export inside one shell is gone in
    the next, and changes nothing in Python."""
    directory = tmp_path / "workspace"
    root = directory.resolve()
    with session(directory) as worker:
        assert call(worker, "sh('cd /; export MARK=set; pwd')").output == "/\n"
        back = call(worker, """import os\nprint(sh('pwd; echo "mark=${MARK:-unset}"'), os.getcwd())""")
        assert back.output == f"{root}\nmark=unset\n {root}\n"
        _ = call(worker, "os.mkdir('sub'); os.chdir('sub'); os.environ['MARK'] = 'py'")
        assert call(worker, "sh('pwd; echo $MARK')").output == f"{root / 'sub'}\npy\n"
        assert call(worker, "WORKSPACE").output == f"PosixPath('{root}')\n"
        _ = call(worker, "print('in calls')")
    assert (directory / "calls/0006.out").read_bytes() == b"in calls\n"
    assert not (directory / "sub/calls").exists()


def test_sh_reads_closed_stdin(tmp_path: Path):
    """An interactive program gets end of input at once instead of hanging the call."""
    with session(tmp_path / "workspace") as worker:
        result = call(worker, """sh('if read -r line; then echo "got"; else echo "eof"; fi')""")
    assert result.output == "eof\n"


def test_sh_keeps_bounded_streams(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        code = f"r = sh('head -c {CAPTURE_BYTES + 10} /dev/zero')\nlen(r.stdout), r.note"
        result = call(worker, code)
    assert result.output == f"({CAPTURE_BYTES}, 'kept the first {CAPTURE_BYTES} bytes of each stream')\n"


def test_sh_timeout_stops_its_command_and_the_call_goes_on(tmp_path: Path):
    """The helper's own timeout stops the command and everything in its group, even a child that ignores
    TERM, and the call continues."""
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        code = "sh(\"trap '' TERM; sleep 30 & echo $! > child; wait\", timeout=1)"
        result = call(worker, code)
    child = int((directory / "child").read_text(encoding="utf-8"))
    assert result.output == f"[sh stopped after 1 seconds; exit {-signal.SIGKILL}]\n"
    assert result.exit_code == 0
    assert not running(child)


def test_sh_drops_output_of_a_lingering_writer(tmp_path: Path):
    """A writer that outlives sh costs one linger, and its later output reaches no call."""
    with session(tmp_path / "workspace") as worker:
        result = call(worker, "r = sh('(sleep 2; echo late) & echo now')\nr.stdout, r.note")
        assert result.output.startswith("('now\\n', 'a process it started still writes")
        assert "late" not in call(worker, "import time; time.sleep(2.5)").output


def test_call_timeout_wins_over_a_longer_sh_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 1)
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        _ = call(worker, "kept = 6")
        result = call(worker, "sh('sleep 30 & echo $! > child; wait', timeout=60)")
        assert "stopped after 1 seconds" in result.output
        assert result.exit_code == 1
        assert call(worker, "kept * 7").output == "42\n"
    assert not running(int((directory / "child").read_text(encoding="utf-8")))


def test_bg_outlives_calls_and_timeouts_and_stops_with_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 1)
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        started = call(worker, "p = bg('echo first; echo oops >&2; sleep 60 & echo $! > child; wait')")
        assert started.jobs == "1 'echo first; echo oops >&2; sleep 60 & e…' running for 0 s"
        _ = call(worker, "import time; time.sleep(0.5)")
        read = call(worker, "r = p.read()\nr.stdout, r.stderr, r.returncode")
        assert read.output == "('first\\n', 'oops\\n', None)\n"
        # A later call times out; the job and its child survive.
        assert "stopped after 1 seconds" in call(worker, "time.sleep(20)").output
        child = int((directory / "child").read_text(encoding="utf-8"))
        assert running(child)
        assert call(worker, "p.done, p.read().stdout").output == "(False, '')\n"
        assert call(worker, "wait(p, timeout=0.1)").jobs.startswith("1 ")
        assert (directory / "bg/0001.out").read_bytes() == b"first\n"
    assert not running(child)


def test_jobs_are_reported_while_running_and_once_when_done(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        _ = call(worker, "done = bg('sleep 0.5; exit 4'); slow = bg('sleep 60')")
        finished = call(worker, "wait(done, timeout=10)\ndone.result()")
        assert finished.output.endswith("4\n")
        assert finished.jobs.startswith("1 'sleep 0.5; exit 4' exit 4; 2 'sleep 60' running for ")
        assert call(worker, "slow.cancel()").jobs == "2 'sleep 60' exit -9"
        assert call(worker, "pass").jobs == ""
        assert "Call it: bg(work())" in call(worker, "bg(print)").output


def test_top_level_await_and_its_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 2)
    code = "import asyncio\nasync def twice(n):\n    await asyncio.sleep(0.1)\n    return 2 * n\n"
    with session(tmp_path / "workspace") as worker:
        assert call(worker, code + "await asyncio.gather(twice(1), twice(2))").output == "[2, 4]\n"
        assert call(worker, "x = await twice(21)\nx").output == "42\n"
        assert call(worker, "await ash('echo async')").output == "async\n"
        stopped = call(worker, "await asyncio.sleep(30)")
        assert "stopped after 2 seconds" in stopped.output
        assert call(worker, "await twice(3)").output == "6\n"
        nested = call(worker, "async def bad():\n    return sh('echo x')\nawait bad()")
        assert "use `await ash(cmd)`" in nested.output


def test_task_jobs_keep_their_output_and_results(tmp_path: Path):
    code = """import asyncio
async def tick(n):
    for i in range(n):
        print('tick', i)
        await asyncio.sleep(0.05)
    return 'done'
async def boom():
    raise ValueError('bad')
t = bg(tick(3))
b = bg(boom())
s = bg(asyncio.sleep(60))"""
    with session(tmp_path / "workspace") as worker:
        started = call(worker, code)
        assert started.output == ""
        assert call(worker, "wait(t, b)\nt.result()").output == "'done'\n"
        assert call(worker, "t.read().stdout").output == "'tick 0\\ntick 1\\ntick 2\\n'\n"
        failed = call(worker, "b.result()")
        assert failed.output.endswith("ValueError: bad\n")
        assert "Traceback" in call(worker, "b.read().stderr").output
        assert call(worker, "s.cancel()\nwait(s, timeout=5)\ns.done").output == "True\n"
        assert "cancelled" in call(worker, "s").output
        assert call(worker, "await t").output == "'done'\n"


def test_a_blocked_event_loop_is_named(tmp_path: Path):
    code = "import time\nasync def block():\n    time.sleep(3)\nb = bg(block())\ntime.sleep(2.6)"
    with session(tmp_path / "workspace") as worker:
        assert "the event loop has been blocked for" in call(worker, code).jobs


def test_processes_of_a_task_job_survive_a_call_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 3)
    directory = tmp_path / "workspace"
    code = """import asyncio
async def later():
    await asyncio.sleep(1)
    await ash('sleep 30 & echo $! > child; wait')
job = bg(later())"""
    with session(directory) as worker:
        _ = call(worker, code)
        assert "stopped after 3 seconds" in call(worker, "import time; time.sleep(20)").output
        child = int((directory / "child").read_text(encoding="utf-8"))
        assert running(child)
    assert not running(child)


def test_parsers(tmp_path: Path):
    page = (
        "<a href='/a'>a</a><form action='/login' method='POST' enctype='multipart/form-data'>"
        "<input name='user' value='x'><input name='pass'><input type=checkbox name=keep>"
        "<select name=role><option value=r1><option value=r2 selected></select>"
        "<textarea name=note>hi</textarea><button name='go' value='1'></button></form>"
        "<script src='/app.js'></script>"
    )
    with session(tmp_path / "workspace") as worker:
        _ = call(worker, f"page = {page!r}")
        assert call(worker, "find_links(page)").output == "['/a', '/login', '/app.js']\n"
        form = (
            "{'action': '/login', 'method': 'post', 'enctype': 'multipart/form-data', "
            "'fields': {'user': 'x', 'pass': '', 'role': 'r2', 'note': 'hi'}, "
            "'options': {'role': ['r1', 'r2']}, 'buttons': ['go=1']}"
        )
        assert call(worker, "find_forms(page)").output == f"[{form}]\n"
        response = "class Response:\n    url = 'http://h/dir/page'\n    text = page\nfind_links(Response())"
        assert call(worker, response).output == "['http://h/a', 'http://h/login', 'http://h/app.js']\n"
        assert call(worker, "as_json(sh('echo [1, 2]')), as_json(b'{}')").output == "([1, 2], {})\n"


SERVER = """import http.server, threading, time
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/slow':
            time.sleep(30)
        self.send_response(302 if self.path == '/moved' else 200)
        self.send_header('Set-Cookie', 'session=abc')
        self.send_header('Location', '/elsewhere')
        self.end_headers()
        self.wfile.write(self.headers.get('Cookie', 'none').encode())
    def log_message(self, *args):
        pass
server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f'http://127.0.0.1:{server.server_address[1]}'"""


def test_web_and_aweb_are_one_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 2)
    with session(tmp_path / "workspace") as worker:
        _ = call(worker, SERVER)
        assert call(worker, "aweb").output == "<aweb: shared httpx client with cookies; await its methods>\n"
        assert call(worker, "web.get(url).text").output == "'none'\n"
        assert call(worker, "(await aweb.get(url)).text").output == "'session=abc'\n"
        assert call(worker, "web.get(url + '/moved').status_code").output == "302\n"
        assert call(worker, "web.headers['X-Test'] = '1'\naweb.headers['X-Test']").output == "'1'\n"
        closed = call(worker, "web.close()\nweb.cookies.get('session'), web.get(url).status_code")
        assert closed.output == "(None, 200)\n"
        assert "stopped after 2 seconds" in call(worker, "web.get(url + '/slow')").output
        assert call(worker, "web.get(url).status_code").output == "200\n"
        hint = call(worker, "aweb.get(url)").output
        assert hint == "<coroutine aweb.get(), not started: await it, or pass it to bg()>\n"
        blocked = call(worker, "async def f():\n    return web.get(url)\nawait f()").output
        assert blocked.endswith(
            "RuntimeError: web.get() would block the event loop; use `await aweb.get(…)`\n"
        )
        assert "kernel.py" not in blocked
        assert "web.stream() is not available" in call(worker, "web.stream('GET', url)").output


def test_a_blocked_model_loop_does_not_stall_the_helpers(tmp_path: Path):
    code = """import time
async def hog():
    time.sleep(5)
job = bg(hog())
time.sleep(0.3)
started = time.monotonic()
results = sh('echo ok').stdout, web.get(url).status_code
results, time.monotonic() - started < 2"""
    with session(tmp_path / "workspace") as worker:
        _ = call(worker, SERVER)
        assert call(worker, code).output == "(('ok\\n', 200), True)\n"


def test_timeout_ends_threads_waiting_on_children(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Threads blocked on their children return once the timeout stops those children, so the call ends."""
    monkeypatch.setattr(worker_module, "CALL_SECONDS", 2)
    monkeypatch.setattr(worker_module, "GRACE_SECONDS", 5)
    code = """from concurrent.futures import ThreadPoolExecutor
with ThreadPoolExecutor(4) as pool:
    list(pool.map(lambda _: sh('sleep 60'), range(4)))"""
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
        assert "the full output could not be saved" in result.message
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
