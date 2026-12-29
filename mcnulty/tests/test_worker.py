import os
import re
import shutil
import signal
import subprocess
from contextlib import suppress
from pathlib import Path
from time import monotonic, sleep

import pytest

from mcnulty import tool
from mcnulty import worker as worker_module
from mcnulty.agent import Worker
from mcnulty.kernel.capture import HEAD_BYTES, OUTPUT_BYTES, call_file
from mcnulty.kernel.shell import CAPTURE_BYTES
from mcnulty.tool import Script
from mcnulty.worker import Cause, Loss, session


@pytest.fixture
def worker(tmp_path: Path):
    with session(tmp_path / "workspace") as run:
        yield run


def call(worker: Worker, code: str, timeout: int | None = None):
    return worker(Script(code=code, timeout=timeout))


def test_long_output_keeps_its_start_and_end(tmp_path: Path):
    """A reply keeps the first and last bytes of a long output, so a final print or traceback survives."""
    code = f"print('x' * {OUTPUT_BYTES}); print('€' * 100000); open('done', 'w').write('ok'); print('END')"
    with session(tmp_path / "workspace") as worker:
        result = call(worker, code)
        assert result.truncated
        assert result.exit_code == 0
        full = call_file(tmp_path / "workspace", result.call).resolve()
        assert full.read_bytes() == ("x" * OUTPUT_BYTES + "\n" + "€" * 100000 + "\nEND\n").encode()
        assert result.output.startswith("x" * HEAD_BYTES + "\n[… ")
        total = len(full.read_bytes())
        assert f"[… {total - OUTPUT_BYTES} bytes cut; full output is {full} …]\n" in result.output
        assert result.output.endswith("€\nEND\n")
        fits = call(worker, f"print('y' * {OUTPUT_BYTES - 1})")
        assert (fits.truncated, fits.output) == (False, "y" * (OUTPUT_BYTES - 1) + "\n")
        error = call(worker, f"print('z' * {2 * OUTPUT_BYTES}); 1 / 0")
        assert error.output.endswith("ZeroDivisionError: division by zero\n")
        assert call(worker, "print(open('done').read())").output == "ok\n"
    assert (tmp_path / "workspace/done").read_text(encoding="utf-8") == "ok"


def test_every_output_is_saved(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        short = call(worker, "print('short')")
        silent = call(worker, "x = 1")
    assert not short.truncated
    assert "calls/" not in short.message + silent.message
    assert (tmp_path / "workspace/calls/0001.out").read_bytes() == b"short\n"
    assert (tmp_path / "workspace/calls/0002.out").read_bytes() == b""


def test_only_a_call_that_stopped_early_names_what_it_saved(tmp_path: Path):
    first = "import json\npages = [1]\ntoken = 'a'\ndef old(): pass"
    second = """import re
from base64 import b64encode
def login(user, *paths, password='x', **rest): pass
class Form: pass
pages.append(2)
_hidden = same = 1
1 / 0
later = 1"""
    with session(tmp_path / "workspace") as worker:
        assert call(worker, first).message == "[call 1]\n"
        failed = call(worker, second)
        assert call(worker, "1 / 0").kept == ""
        assert call(worker, "import os; 1 / 0").kept == ""
        stopped = call(worker, "rows = {'a': 1}\nimport time; time.sleep(20)", 1)
        assert call(worker, "token = 'b'").message == "[call 6]\n"
    names = "login(user, *paths, password=…, **rest), Form (class), pages (list of 2), same (int)"
    assert failed.kept == names
    assert failed.message.endswith(f"ZeroDivisionError: division by zero\n\n[saved before the stop: {names}]")
    assert stopped.kept == "rows (dict of 1)"


def test_the_inventory_says_which_call_set_a_name(tmp_path: Path):
    codes = (
        "import json\nfrom base64 import b64encode\nrows = [1]\nr = object()\ngone = 1",
        "def probe(path): return [rows for rows in ()]\ndel gone",
        "for _ in range(9): r = object()",
        "rows = 5\n1 / 0\nr = 1",
    )
    with session(tmp_path / "workspace") as worker:
        results = [call(worker, code) for code in codes]
    imports = "imports: json, b64encode"
    assert [result.names for result in results] == [
        f"variables: rows (list of 1, call 1), r (object, call 1), gone (int, call 1); {imports}",
        f"functions: probe(path); variables: rows (list of 1, call 1), r (object, call 1); {imports}",
        f"functions: probe(path); variables: rows (list of 1, call 1), r (object, call 3); {imports}",
        f"functions: probe(path); variables: rows (int, call 4), r (object, call 3); {imports}",
    ]


def test_the_inventory_keeps_functions_and_the_newest_names(tmp_path: Path):
    code = "def login(): pass\nfor i in range(20_000): globals()[f'n{i:05d}'] = i\ndel i"
    with session(tmp_path / "workspace") as worker:
        names = call(worker, code).names
    functions, _, variables = names.partition("; variables: ")
    assert functions == "functions: login()"
    earlier, _, rest = variables.partition(" earlier, ")
    shown = rest.split("), ")
    assert int(earlier) + len(shown) == 20_000
    assert shown[-1] == "n19999 (int, call 1)"
    assert len(names) < 4096


def test_names_survive_odd_objects_and_free_what_is_deleted(tmp_path: Path):
    code = """import weakref
class Odd(list):
    def __len__(self): raise RuntimeError
    __class__ = property(lambda self: 1 / 0)
odd = Odd()
class Big: pass
big = Big()
seen = weakref.ref(big)"""
    with session(tmp_path / "workspace") as worker:
        assert "odd" in call(worker, code).names
        assert call(worker, "del big\nseen() is None").output == "True\n"
        assert "odd" in call(worker, "odd = Odd()\n1 / 0").kept


def test_session(tmp_path: Path):
    with session(tmp_path / "first/workspace") as worker:
        first = """from pathlib import Path
import os
Path('factors.txt').write_text('6\\n7\\n')
print(os.getcwd())"""
        assert call(worker, first).output == f"{(tmp_path / 'first/workspace').resolve()}\n"
        second = """a, b = map(int, Path('factors.txt').read_text().split())
print(a * b)"""
        assert call(worker, second).output == "42\n"
        assert "ZeroDivisionError" in call(worker, "f = open('factors.txt'); 1/0").message
        assert call(worker, "print(f.read().strip()); f.close()").output == "6\n7\n"
        assert "SyntaxError" in call(worker, "for").message
        assert call(worker, "os.chdir('/'); print(a)").output == "6\n"
        assert call(worker, "print(os.getcwd())").output == "/\n"
    with session(tmp_path / "second/workspace") as worker:
        assert "NameError" in call(worker, "print(a)").message


@pytest.mark.parametrize(
    ("code", "shell"),
    [
        ("ls -la /tmp | head", True),
        ("# list them\nURL=http://shop.test\nls -l $URL", True),
        ("cd /tmp && ls", True),
        ("ls install me", True),
        ("for f in /tmp/*; do echo $f; done", True),
        ("import os\n!ls", True),
        ("for", False),
        ("print('a'", False),
        ("for f in files\n    print(f)", False),
        ("ls = [1, 2", False),
        ("x = 'ls -la", False),
        ("missing + 1", False),
    ],
)
def test_shell_sent_as_python_gets_a_hint(tmp_path: Path, code: str, shell: bool):
    with session(tmp_path / "workspace") as worker:
        message = call(worker, code).message
        assert "SyntaxError" in message or "NameError" in message
        assert ("Wrap a shell command in sh(" in message) is shell


def test_output_channels(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        code = """import os, subprocess
print('one')
os.write(2, b'two\\n')
subprocess.run(['sh', '-c', 'echo three; echo four >&2'])
print('five', end='')"""
        assert call(worker, code).output == "one\ntwo\nthree\nfour\nfive"
        assert "EOFError" in call(worker, "input()").message
        assert call(worker, "print(6)").output == "6\n"
        background = "p = subprocess.Popen(['sh', '-c', 'echo seven; sleep 60; echo late'])"
        assert call(worker, background).output == "seven\n"
        assert call(worker, "print(8); p.kill(); p.wait()").output == "8\n-9\n"


def test_interpreter_exit(tmp_path: Path):
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        result = call(worker, "import os; open('partial', 'w').write('ok'); os._exit(5)")
    assert result.loss == Loss(Cause.EXIT, "The interpreter exited with status 5.")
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
    monkeypatch.setattr(tool, "CALL_SECONDS", 1)
    directory = tmp_path / "workspace"
    earlier = 0
    try:
        with session(directory) as worker:
            first = """import subprocess
child = subprocess.Popen(["sleep", "30"])
open("earlier", "w").write(str(child.pid))
"""
            assert call(worker, first).exit_code == 0
            earlier = int((directory / "earlier").read_text(encoding="utf-8"))
            assert running(earlier)
            second = """import subprocess, time
child = subprocess.Popen(["sleep", "30"])
open("later", "w").write(str(child.pid))
time.sleep(20)
"""
            result = call(worker, second)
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
    monkeypatch.setattr(tool, "CALL_SECONDS", 1)
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        code = """value = 6
open('partial', 'w').write('ok')
import time
try:
    time.sleep(20)
except Exception:
    pass"""
        result = call(worker, code)
        assert result.exit_code == 1
        assert "stopped after 1 seconds" in result.output
        assert call(worker, "print(value * 7)").output == "42\n"
    assert (directory / "partial").read_text(encoding="utf-8") == "ok"


def test_call_that_ignores_the_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tool, "CALL_SECONDS", 1)
    monkeypatch.setattr(worker_module, "GRACE_SECONDS", 1)
    code = """import time
while True:
    try:
        time.sleep(20)
    except BaseException:
        pass"""
    with session(tmp_path / "workspace") as worker:
        lost = call(worker, code)
        assert lost.loss
        assert lost.loss.cause is Cause.NOT_STOPPED
        assert "The call did not stop within 1 seconds of its time limit" in lost.message
        assert call(worker, "print(6 * 7)").output == "42\n"


def test_machine_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Model code runs on the first python3 on PATH with the controller's environment."""
    monkeypatch.setenv("MCNULTY_TEST", "inherited")
    with session(tmp_path / "workspace") as worker:
        code = "import os, shutil, sys; print(os.environ['MCNULTY_TEST'], sys.executable)"
        result = call(worker, code)
    assert result.output == f"inherited {shutil.which('python3')}\n"


def test_the_kernel_keeps_its_modules_apart(tmp_path: Path):
    """Model code finds its own `shell` and `names`, never the kernel's, and a process it spawns starts no
    second kernel."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _ = (workspace / "shell.py").write_text("OWNER = 'model'", encoding="utf-8")
    spawn = """
import multiprocessing, sys
print([path for path in sys.path if path.endswith('kernel')])
sys.path.insert(0, '')
import shell
print(shell.OWNER)
try:
    import names
except ImportError:
    print('no names')
with multiprocessing.get_context('spawn').Pool(1) as pool:
    print(pool.apply(abs, (-3,)))"""
    with session(workspace) as worker:
        result = worker(Script(timeout=30, code=spawn))
        assert result.output == "[]\nmodel\nno names\n3\n", result.output
        pickled = "import pickle; pickle.loads(pickle.dumps(sh('echo kept'))).stdout"
        assert call(worker, pickled).output == "'kept\\n'\n"


def test_import_finds_files_in_the_workspace_after_everything_installed(tmp_path: Path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for name in ("helper_mod", "json"):
        _ = (workspace / f"{name}.py").write_text("OWNER = 'model'", encoding="utf-8")
    with session(workspace) as worker:
        code = "import os; os.chdir('/')\nimport helper_mod, json\nhelper_mod.OWNER, json.loads('[1]')"
        assert call(worker, code).output == "('model', [1])\n"


def test_model_code_can_use_worker_processes(tmp_path: Path):
    """Pickle and multiprocessing look up the model's own functions, as they do in a script."""
    code = """
import sys
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import Pool
sys.stdout.reconfigure(line_buffering=True)
def square(x):
    return x * x
with Pool(2) as pool:
    print(pool.map(square, [1, 2, 3]))
with ProcessPoolExecutor(2) as pool:
    print(list(pool.map(square, [4, 5])))"""
    with session(tmp_path / "workspace") as worker:
        assert worker(Script(timeout=20, code=code)).output == "[1, 4, 9]\n[16, 25]\n"


def test_worker_processes_run_commands_and_stop(tmp_path: Path):
    """Leaving a pool stops its busy workers, and a lost interpreter is noticed while one still runs."""
    code = """
import os, time
from multiprocessing import Pool, Process
def echo(n):
    return sh(f'echo {n}').stdout
with Pool(2) as pool:
    print(pool.map(echo, [1, 2]))
    pool.apply_async(time.sleep, (60,))
    time.sleep(0.5)
print('left')"""
    lose = "Process(target=time.sleep, args=(20,)).start(); os._exit(5)"
    with session(tmp_path / "workspace") as worker:
        assert worker(Script(timeout=15, code=code)).output == "['1\\n', '2\\n']\nleft\n"
        started = monotonic()
        assert worker(Script(timeout=15, code=lose)).loss
        assert monotonic() - started < 10


def test_a_fork_of_a_fork_has_the_helpers_and_passes_on_its_status(worker: Worker):
    code = """import os, sys
def status(child):
    return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
if (child := os.fork()) == 0:
    if (grandchild := os.fork()) == 0:
        sys.exit(int(sh('echo 7').stdout))
    sys.exit(status(grandchild))
status(child)"""
    # Python warns about each fork first.
    assert call(worker, code, 10).output.endswith("\n7\n")


def test_traceback_shows_only_model_code(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        result = call(worker, "def divide():\n    return 1 / 0\ndivide()")
    assert result.output.startswith("Traceback (most recent call last):\n")
    assert 'File "<call>", line 3' in result.output
    assert "ZeroDivisionError" in result.output
    assert "exec(" not in result.output
    assert "kernel" not in result.output


def test_call_sets_its_own_timeout(worker: Worker, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tool, "CALL_SECONDS", 1)
    longer = Script(code="import time; time.sleep(2); print('done')", timeout=5)
    assert worker(longer).output == "done\n"
    shorter = worker(Script(code="time.sleep(5)", timeout=1))
    assert "stopped after 1 seconds" in shorter.output


def test_a_final_expression_is_shown(worker: Worker):
    assert call(worker, "x = 20\nx + 22").output == "42\n"
    assert call(worker, "x = 5").output == ""
    assert call(worker, "None").output == ""
    assert call(worker, "").output == ""
    assert call(worker, "print('a')\n'b'").output == "a\n'b'\n"
    assert call(worker, "_").output == "'b'\n"
    bad = "class Bad:\n    def __repr__(self):\n        raise ValueError('no')\nBad()"
    assert call(worker, bad).output == "<repr failed: ValueError: no>\n"
    hint = call(worker, "async def f():\n    return 1\nf()")
    assert hint.output == "<coroutine f(), not started: await it, or pass it to bg()>\n"


def test_sh_returns_streams_and_status_apart_from_the_call(worker: Worker):
    quiet = call(worker, "r = sh('echo out; echo err >&2; exit 7')")
    assert (quiet.output, quiet.exit_code) == ("[sh exit 7: 'echo out; echo err >&2; exit 7']\n", 0)
    assert "r (Result, call 1)" in quiet.names
    assert call(worker, "r.stdout, r.stderr, r.returncode").output == "('out\\n', 'err\\n', 7)\n"
    assert call(worker, "r").output == "out\nerr\n[exit 7]\n"
    assert call(worker, "repr(r)").output == "'<Result exit 7, 4 B stdout, 4 B stderr>'\n"
    assert call(worker, "sh('echo fine')").output == "fine\n"


def test_helpers_are_builtins_that_model_names_only_shadow(worker: Worker):
    assert call(worker, "x = 1").names == "variables: x (int, call 1)"
    assert call(worker, "sh = lambda cmd: cmd").names == "functions: sh(cmd); variables: x (int, call 1)"
    assert call(worker, "del sh\nsh('echo back')").output == "back\n"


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
        shown = call(worker, "bg('true')").output
        assert f"output in {root}/bg/0001.out and .err" in shown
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
        command = f"head -c {CAPTURE_BYTES + 10} /dev/zero | tee /dev/stderr"
        code = f"r = sh({command!r})\nlen(r.stdout), len(r.stderr), r.note"
        result = call(worker, code)
    note = f"kept the first {CAPTURE_BYTES} bytes of each stream"
    assert result.output.startswith(f"({CAPTURE_BYTES}, {CAPTURE_BYTES}, {note!r})\n[sh {note}: ")


def test_sh_timeout_stops_its_command_and_the_call_goes_on(tmp_path: Path):
    """The helper's own timeout stops the command and everything in its group, even a child that ignores
    TERM, and the call continues."""
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        code = "sh(\"trap '' TERM; sleep 30 & echo $! > child; wait\", timeout=1)"
        result = call(worker, code)
    child = int((directory / "child").read_text(encoding="utf-8"))
    assert result.output == f"[stopped after 1 seconds; exit {-signal.SIGKILL}]\n"
    assert result.exit_code == 0
    assert not running(child)


def test_sh_drops_output_of_a_lingering_writer(worker: Worker):
    """A writer that outlives sh costs one linger, and its later output reaches no call."""
    result = call(worker, "r = sh('(sleep 2; echo late) & echo now')\nr.stdout, r.note")
    assert result.output.startswith("('now\\n', 'a process it started still writes")


def test_call_timeout_wins_over_a_longer_sh_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tool, "CALL_SECONDS", 1)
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
    monkeypatch.setattr(tool, "CALL_SECONDS", 1)
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        started = call(worker, "p = bg('echo first; echo oops >&2; sleep 60 & echo $! > child; wait')")
        # On a busy machine the job may already have written when the reply is made.
        running_job = r"1 'echo first; echo oops >&2; sleep 60 & e…' running for \d+ s(, \d+ B unread)?"
        assert re.fullmatch(running_job, started.jobs)
        _ = call(worker, "import time; time.sleep(0.5)")
        read = call(worker, "r = p.read()\nr.stdout, r.stderr, r.returncode")
        assert read.output == "('first\\n', 'oops\\n', None)\n"
        # A later call times out; the job and its child survive.
        assert "stopped after 1 seconds" in call(worker, "time.sleep(20)").output
        child = int((directory / "child").read_text(encoding="utf-8"))
        assert running(child)
        assert call(worker, "p.done, p.read().stdout").output == "(False, '')\n"
        assert call(worker, "wait(p, timeout=0.1)").jobs.startswith("1 ")
        assert "job 1 is still running" in call(worker, "p.result()").output
        assert (directory / "bg/0001.out").read_bytes() == b"first\n"
    assert not running(child)


def test_jobs_are_reported_while_running_and_once_when_done(worker: Worker):
    _ = call(worker, "done = bg('sleep 0.5; exit 4'); slow = bg('sleep 60')")
    finished = call(worker, "wait(done, timeout=10)\ndone.result()")
    assert finished.output.endswith("4\n")
    assert finished.jobs.startswith("1 'sleep 0.5; exit 4' exit 4; 2 'sleep 60' running for ")
    assert call(worker, "slow.cancel()").jobs == "2 'sleep 60' cancelled"
    assert call(worker, "pass").jobs == ""
    assert "Call it: bg(work())" in call(worker, "bg(print)").output


def test_top_level_await_and_its_timeout(worker: Worker, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tool, "CALL_SECONDS", 2)
    code = "import asyncio\nasync def twice(n):\n    await asyncio.sleep(0.1)\n    return 2 * n\n"
    assert call(worker, code + "await asyncio.gather(twice(1), twice(2))").output == "[2, 4]\n"
    assert call(worker, "x = await twice(21)\nx").output == "42\n"
    assert call(worker, "await ash('echo async')").output == "async\n"
    stopped = call(worker, "await asyncio.sleep(30)")
    assert "stopped after 2 seconds" in stopped.output
    assert call(worker, "await twice(3)").output == "6\n"
    nested = call(worker, "async def inner():\n    return sh('echo x')\nawait inner()")
    assert nested.output == "x\n"
    gathered = call(worker, "await asyncio.gather(inner())")
    assert "use `await ash(cmd)`" in gathered.output


def test_a_final_await_reaches_a_task_made_in_the_lines_before(worker: Worker):
    code = "import asyncio\nt = asyncio.create_task(asyncio.sleep(0, 'slept'))\nawait t"
    result = call(worker, code)
    assert (result.output, result.names) == ("'slept'\n", "variables: t (Task, call 1); imports: asyncio")


@pytest.mark.parametrize("task", ["asyncio.sleep(0)", "asyncio.create_task(asyncio.sleep(0))"])
def test_lines_before_a_final_await_stay_where_the_timeout_reaches_them(worker: Worker, task: str):
    code = f"""import asyncio, threading
async def nothing(): pass
wait(bg(nothing()))
here = threading.current_thread() is threading.main_thread()
work = {task}
await work"""
    assert call(worker, code).exit_code == 0
    assert call(worker, "here").output == "True\n"


def test_a_coroutine_that_swallows_the_stop_is_silent_afterwards(worker: Worker):
    code = """import asyncio
async def tick():
    while True:
        await asyncio.sleep(.01)
        print('from a task')
async def poll():
    global ticking
    ticking = asyncio.create_task(tick())
    while True:
        try:
            await asyncio.sleep(.01)
        except:
            pass
        print('again')
await poll()"""
    assert "again" in call(worker, code, timeout=1).output
    later = call(worker, "import time; time.sleep(.5)").output
    assert "from a task" in later
    assert "again" not in later


def test_task_jobs_keep_their_output_and_results(worker: Worker):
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
    started = call(worker, code)
    assert started.output == ""
    assert call(worker, "wait(t, b)\nt.result()").output == "'done'\n"
    assert call(worker, "t.read().stdout").output == "'tick 0\\ntick 1\\ntick 2\\n'\n"
    failed = call(worker, "b.result()")
    assert failed.output.endswith("ValueError: bad\n")
    assert "concurrent" not in failed.output
    assert "asyncio" not in failed.output
    awaited = call(worker, "await boom()").output
    assert awaited.endswith("ValueError: bad\n")
    assert "asyncio" not in awaited
    assert "mcnulty/kernel" not in awaited
    assert "Traceback" in call(worker, "b.read().stderr").output
    assert call(worker, "s.cancel()\nwait(s, timeout=5)\ns.done").output == "True\n"
    assert "cancelled" in call(worker, "s").output
    assert call(worker, "await t").output == "'done'\n"


def test_a_blocked_event_loop_is_named(worker: Worker):
    code = "import time\nasync def block():\n    time.sleep(5)\nb = bg(block())\ntime.sleep(3.5)"
    assert "the event loop has been blocked for" in call(worker, code).jobs


def test_processes_of_a_task_job_survive_a_call_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tool, "CALL_SECONDS", 3)
    directory = tmp_path / "workspace"
    code = """import asyncio
import os
async def later():
    while not os.path.exists('go'):
        await asyncio.sleep(0.05)
    await ash('sleep 30 & echo $! > child; wait')
job = bg(later())"""
    with session(directory) as worker:
        _ = call(worker, code)
        # The job starts its command during the call that times out.
        later = "import time; open('go', 'w').close(); time.sleep(20)"
        assert "stopped after 3 seconds" in call(worker, later).output
        child = int((directory / "child").read_text(encoding="utf-8"))
        assert running(child)
    assert not running(child)


def test_a_blocked_model_loop_does_not_stall_the_helpers(worker: Worker):
    code = """import time
async def hog():
    time.sleep(60)
job = bg(hog())
time.sleep(0.3)
started = time.monotonic()
result = sh('echo ok').stdout
result, time.monotonic() - started < 10"""
    assert call(worker, code).output == "('ok\\n', True)\n"


def test_timeout_ends_threads_waiting_on_children(worker: Worker, monkeypatch: pytest.MonkeyPatch):
    """Threads blocked on their children return once the timeout stops those children, so the call ends."""
    monkeypatch.setattr(tool, "CALL_SECONDS", 2)
    monkeypatch.setattr(worker_module, "GRACE_SECONDS", 5)
    code = """from concurrent.futures import ThreadPoolExecutor
with ThreadPoolExecutor(4) as pool:
    list(pool.map(lambda _: sh('sleep 60'), range(4)))"""
    assert "stopped after 2 seconds" in call(worker, code).output
    assert call(worker, "print(6 * 7)").output == "42\n"


def test_timeout_outside_the_model_code(worker: Worker, monkeypatch: pytest.MonkeyPatch):
    """A timeout while the kernel reports an exit is caught like any other."""
    monkeypatch.setattr(tool, "CALL_SECONDS", 1)
    code = """import time
class Slow:
    def __str__(self):
        time.sleep(5)
        return 'slow'
raise SystemExit(Slow())"""
    assert "stopped after 1 seconds" in call(worker, code).output
    assert call(worker, "print(6 * 7)").output == "42\n"


def test_unsaved_output_keeps_the_session(worker: Worker):
    """A calls/ folder the model replaced with a file loses only the saved output."""
    replaced = call(worker, "import shutil; shutil.rmtree('calls'); open('calls', 'w').close()")
    assert replaced.exit_code == 0
    result = call(worker, f"print('y' * {OUTPUT_BYTES + 1})")
    assert result.truncated
    assert "the full output could not be saved" in result.message
    assert call(worker, "print(6 * 7)").output == "42\n"


def test_timeout_spares_children_of_earlier_processes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A process from an earlier call may start a child during a later call. The later timeout spares it."""
    monkeypatch.setattr(tool, "CALL_SECONDS", 3)
    directory = tmp_path / "workspace"
    late = 0
    try:
        with session(directory) as worker:
            script = "while [ ! -e go ]; do sleep 0.05; done; sleep 30 & echo $! > late; wait"
            _ = call(worker, f"import subprocess\np = subprocess.Popen(['bash', '-c', {script!r}])")
            # The earlier process starts its child during the call that times out.
            later = "import time; open('go', 'w').close(); time.sleep(20)"
            assert "stopped after 3 seconds" in call(worker, later).output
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


def test_a_name_that_is_not_a_string(worker: Worker):
    _ = call(worker, "globals()[1] = 'one'")
    assert call(worker, "print(6 * 7)").output == "42\n"


def test_the_stop_repeats_until_the_call_ends(worker: Worker):
    """Code that swallows the first stop, or cancels SIGALRM, is still stopped."""
    swallow = "import time\ntry:\n    time.sleep(30)\nexcept BaseException:\n    pass\ntime.sleep(30)"
    alarm = (
        "import signal, time\nsignal.signal(signal.SIGALRM, signal.SIG_IGN)\nsignal.alarm(0)\ntime.sleep(30)"
    )
    for code in (swallow, alarm):
        stopped = call(worker, code, timeout=1)
        assert "stopped after 1 seconds" in stopped.output
        assert stopped.exit_code == 1
    late = call(
        worker, "import time\ntry:\n    time.sleep(30)\nexcept BaseException:\n    sh('echo late')", 1
    )
    assert "late" not in late.output
    assert call(worker, "sh('echo ok')").output == "ok\n"


@pytest.mark.parametrize(
    "body",
    [
        "try: time.sleep(0.05)\n        except: pass",
        "try: work()\n        except:\n            failed += 1",
        "try:\n            try: time.sleep(0.05)\n            except: pass\n        except: pass",
    ],
    ids=["one-line", "function", "nested"],
)
def test_a_bare_except_in_a_loop_cannot_swallow_the_timeout(worker: Worker, body: str):
    """The code around the loop still cleans up, and later calls run the same function undisturbed."""
    code = f"""import time
failed, ended, tries = 0, False, 10**9
def work():
    time.sleep(0.05)
def attempt():
    global failed
    for _ in range(tries):
        {body}
try:
    attempt()
finally:
    ended = True"""
    stopped = call(worker, code, 1)
    assert "stopped after 1 seconds" in stopped.output
    later = "import sys\ntries = 2\nattempt()\nended, sys.monitoring.get_local_events(4, attempt.__code__)"
    assert call(worker, later).output == "(True, 0)\n"


def test_the_timeout_works_without_free_descriptors(worker: Worker, monkeypatch: pytest.MonkeyPatch):
    """Finding a call's processes needs a descriptor. Code that used them all is still stopped."""
    monkeypatch.setattr(worker_module, "GRACE_SECONDS", 5)
    code = """import resource, time
_, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
resource.setrlimit(resource.RLIMIT_NOFILE, (400, hard))
held = []
try:
    while True:
        held.append(open('/dev/null'))
except OSError:
    pass
time.sleep(30)"""
    assert "stopped after 1 seconds" in call(worker, code, 1).output


@pytest.mark.parametrize(
    ("wait", "then"),
    [("time.sleep(30)", "time.sleep(30)"), ("time.sleep(30)", "pass"), ("await asyncio.sleep(30)", "pass")],
    ids=["goes-on", "ends", "async"],
)
def test_the_timeout_stops_processes_started_while_unwinding(tmp_path: Path, wait: str, then: str):
    directory = tmp_path / "workspace"
    code = f"""import asyncio, subprocess, time
try:
    {wait}
except BaseException:
    child = subprocess.Popen(['sleep', '30'])
    open('child', 'w').write(str(child.pid))
    {then}"""
    with session(directory) as worker:
        assert "stopped after 1 seconds" in call(worker, code, 1).output
        assert not running(int((directory / "child").read_text(encoding="utf-8")))


@pytest.mark.parametrize("first", ["pass", "time.sleep(30)"], ids=["finished", "stopped"])
def test_a_task_of_an_earlier_call_prints_into_the_current_one(worker: Worker, first: str):
    """Libraries such as Playwright call the model's handlers in such tasks. A command that fails there is
    not reported as the current call's."""
    code = f"""import asyncio, os, time
async def late():
    while not os.path.exists('go'):
        await asyncio.sleep(0.05)
    print('late print')
    await ash('exit 3')
task = asyncio.create_task(late())
await asyncio.sleep(0)
{first}"""
    _ = call(worker, code, 1)
    second = "open('go', 'w').close()\nwhile not task.done():\n    time.sleep(0.05)"
    assert call(worker, second, 10).output == "late print\n"
    own = call(worker, "async def two():\n    await ash('exit 4')\nawait asyncio.gather(two())\npass")
    assert own.output == "[sh exit 4: 'exit 4']\n"


def test_an_exit_from_a_task_keeps_the_event_loop(worker: Worker):
    code = """import asyncio, sys
async def leave(error):
    raise error
first = bg(leave(SystemExit(3)))
second = bg(leave(KeyboardInterrupt()))
await asyncio.sleep(0.2)"""
    _ = call(worker, code, 5)
    assert call(worker, "await asyncio.sleep(0.1)\nawait ash('echo ok')", 5).output == "ok\n"
    assert call(worker, "bg(asyncio.sleep(0)); await asyncio.sleep(0.1)", 5).exit_code == 0


def test_the_interpreter_survives_damage_to_its_process(worker: Worker):
    """Model code can close descriptors, replace sys.stdout, fork, signal the interpreter or bind names
    that are not valid UTF-8. Each reply still arrives."""
    assert call(worker, "globals()['\\ud800'] = 1\nprint('\\ud800')").exit_code == 0
    assert call(worker, "print('a\\x00b')").output == "a\ufffdb\n"
    assert call(worker, "import os\nos.closerange(0, 200)").exit_code == 0
    assert call(worker, "import sys, builtins\nsys.stdout = sys.stderr = None\ndel builtins.sh").output == ""
    assert call(worker, "print(6 * 7)").output == "42\n"
    assert call(worker, "import os, signal\nos.kill(os.getpid(), signal.SIGTERM)").exit_code == 0
    assert call(worker, "import os\nif os.fork() == 0:\n    print('child')").exit_code == 0
    assert call(worker, "exit(4)").exit_code == 4
    assert call(worker, "sh('echo ok')").output == "ok\n"


def test_an_alarm_or_interrupt_between_calls_does_not_end_the_interpreter(worker: Worker):
    pid = int(call(worker, "import os, signal\nos.getpid()").output)
    _ = call(worker, "signal.setitimer(signal.ITIMER_REAL, 0.5)")
    sleep(1)
    os.kill(pid, signal.SIGINT)
    assert call(worker, "print(6 * 7)").output == "42\n"
    assert call(worker, "signal.raise_signal(signal.SIGINT)").output.endswith("KeyboardInterrupt\n")


@pytest.mark.parametrize(
    "code",
    [
        "class Coded(Exception):\n    def __str__(self):\n        return 5\n"
        + "async def fail():\n    raise Coded\nwait(bg(fail()))",
        f"def huge():\n    return 0x{'f' * 4000}",
    ],
    ids=["error-text", "huge-number"],
)
def test_code_that_cannot_be_printed_does_not_end_the_interpreter(worker: Worker, code: str):
    assert call(worker, code).exit_code == 0
    assert call(worker, "print(6 * 7)").output == "42\n"


def test_a_wrapped_or_closed_stdout_loses_nothing(worker: Worker):
    wrap = "import io, sys\nsys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')\n"
    for _ in range(2):
        assert call(worker, wrap + "print('kept')").output == "kept\n"
    failed = call(worker, wrap + "print('kept')\n1 / 0").output
    assert failed.startswith("kept\nTraceback")
    assert call(worker, "print('last')\nsys.stdout.close()").output == "last\n"
    assert call(worker, "print('open', flush=True)").output == "open\n"


def test_a_program_that_makes_the_pipe_non_blocking_does_not_break_print(worker: Worker):
    result = call(worker, "import os\nos.set_blocking(1, False)\nprint('x' * 3_000_000)")
    assert result.exit_code == 0, result.output
    assert call(worker, "os.path.getsize('calls/0001.out')").output == "3000001\n"


def test_a_stalled_interpreter_is_replaced(worker: Worker, monkeypatch: pytest.MonkeyPatch):
    """A request the interpreter does not read cannot hang the controller."""
    monkeypatch.setattr(worker_module, "GRACE_SECONDS", 1)
    pid = int(call(worker, "import os\nos.getpid()").output)
    os.kill(pid, signal.SIGSTOP)
    lost = call(worker, "x = '" + "y" * 1_000_000 + "'", 1)
    assert lost.loss
    assert lost.loss.cause is Cause.NOT_STOPPED
    assert call(worker, "print(6 * 7)").output == "42\n"


def test_a_bg_job_started_in_a_call_that_times_out_survives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tool, "CALL_SECONDS", 1)
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        code = "p = bg('sleep 30 & echo $! > child; wait')\nimport time; time.sleep(20)"
        assert "stopped after 1 seconds" in call(worker, code).output
        child = int((directory / "child").read_text(encoding="utf-8"))
        assert running(child)
        assert call(worker, "p.done").output == "False\n"
    assert not running(child)


def test_output_after_a_call_reaches_no_reply_or_file(tmp_path: Path):
    directory = tmp_path / "workspace"
    with session(directory) as worker:
        first = call(worker, "import subprocess\np = subprocess.Popen(['sh', '-c', 'sleep 1.5; echo late'])")
        second = call(worker, "import time; time.sleep(2)")
    assert "late" not in first.output + second.output
    assert (directory / "calls/0001.out").read_bytes() == b""
    assert b"late" not in (directory / "calls/0002.out").read_bytes()


def test_wait_variants(worker: Worker):
    first = call(
        worker, "a = bg('sleep 0.2'); b = bg('sleep 30')\nwait(a, b, first=True)\na.done, b.done", 10
    )
    assert first.output == "(True, False)\n"
    assert call(worker, "b.cancel(); c = bg('sleep 0.2')\nwait()\nc.done", 10).output == "True\n"
    refused = call(worker, "async def f():\n    wait()\nawait f()")
    assert "use `await job`" in refused.output
    assert call(worker, "d = bg('exit 3')\nawait d").output == "3\n"


def test_commands_take_the_forms_of_subprocess(worker: Worker, tmp_path: Path):
    def shown(code: str):
        return call(worker, code, 10).output

    place = tmp_path / "it's here"
    place.mkdir()
    assert shown("sh(['printf', '%s,', 'a b', '$HOME', 3])") == "a b,$HOME,3,\n"
    assert shown(f"sh('pwd -P', cwd={str(place)!r})") == f"{place.resolve()}\n"
    assert shown("sh('echo $A $HOME', env={'A': 1, 'HOME': 'h'})") == "1 h\n"
    assert shown("sh('cat', input='text')") == "text\n"
    assert shown("await ash(['cat'], input=b'bytes', timeout='5')") == "bytes\n"
    assert shown("sh('true', input='x' * 1_000_000).returncode") == "0\n"
    assert shown("sh('echo a; echo b >&2').output") == "'a\\nb\\n'\n"
    assert "timeout takes seconds, such as 30, not 'soon'" in shown("sh('true', timeout='soon')")
    assert "expected a command string or a list of arguments, not []" in shown("sh([])")
    assert "input takes text, bytes or a Result, not int" in shown("sh('cat', input=1)")


def test_commands_take_the_arguments_of_subprocess_run(worker: Worker):
    def shown(code: str):
        return call(worker, code, 10).output

    same = "shell=True, capture_output=True, text=True, universal_newlines=True"
    assert shown(f"sh('echo a', {same})") == "a\n"
    assert shown(f"await ash('echo a', {same})") == "a\n"
    assert "text=False is not supported: output is always text" in shown("sh('true', text=False)")
    assert "shell=False is not supported: a command always runs in bash" in shown("sh('true', shell=False)")
    refused = shown("await ash('true', capture_output=False)")
    assert "capture_output=False is not supported: both streams are always captured" in refused
    assert "sh() got an unexpected keyword argument 'bufsize'" in shown("sh('true', bufsize=1)")


def test_check_raises_what_went_wrong(worker: Worker):
    def shown(code: str):
        return call(worker, code, 10).output

    assert shown("sh('echo fine', check=True)") == "fine\n"
    # The traceback says it all, so the reply has no line about a failed command.
    failed = "CommandFailed: exit 7: 'echo out; echo err >&2; exit 7'\nout\nerr\n"
    assert shown("sh('echo out; echo err >&2; exit 7', check=True)").endswith(failed)
    assert shown("await ash('echo out; echo err >&2; exit 7', check=True)").endswith(failed)
    stopped = shown("sh('echo start; sleep 30', timeout=1, check=True)")
    assert stopped.endswith(
        f"CommandFailed: stopped after 1 seconds; exit {-signal.SIGKILL}: 'echo start; sleep 30'\nstart\n"
    )
    code = """import pickle, subprocess
try:
    sh('seq 5000; echo err >&2; exit 3', check=True)
except subprocess.CalledProcessError as error:
    e = pickle.loads(pickle.dumps(error))
e.returncode, e.cmd, len(e.stdout), e.stderr, len(str(e)) < 2100, str(e)[-8:]"""
    assert shown(code) == "(3, 'seq 5000; echo err >&2; exit 3', 23893, 'err\\n', True, '5000\\nerr')\n"


def test_a_result_reads_as_its_text(worker: Worker):
    def shown(code: str):
        return call(worker, code, 10).output

    assert (
        shown("r = sh('echo Out; echo err >&2')\n'Out' in r, 'err' in r, 'no' in r")
        == "(True, True, False)\n"
    )
    assert shown("len(r), r[:3], r[-1], r.exit_code") == "(8, 'Out', '\\n', 0)\n"
    assert shown("r.strip(), r.split(), r.splitlines()") == "('Out\\nerr', ['Out', 'err'], ['Out', 'err'])\n"
    assert shown("r.split('\\n', maxsplit=1), r.find('err')") == "(['Out', 'err\\n'], 4)\n"
    assert shown("r.startswith('Out'), r.endswith('err\\n')") == "(True, True)\n"
    assert (
        shown("r.replace('err', 'x'), r.lower(), r.upper()")
        == "('Out\\nx\\n', 'out\\nerr\\n', 'OUT\\nERR\\n')\n"
    )
    assert shown("r == sh('echo Out; echo err >&2'), r == str(r), len({r, r})") == "(True, False, 1)\n"
    assert shown("r") == "Out\nerr\n"
    assert shown("empty = sh('true')\nbool(empty), len(empty)") == "(True, 0)\n"
    assert shown("j = bg('echo job')\nwait(j)\n'job' in j.read()") == "True\n"
    assert "'Result' object is not iterable" in shown("for line in r: pass")
    assert "wait() takes jobs, not <Result" in shown("wait(r)")


def test_jobs_take_the_forms_of_subprocess(worker: Worker):
    def shown(code: str):
        return call(worker, code, 10).output

    assert shown("a = bg(['sh', '-c', 'echo $A; pwd; exit 3'], cwd='/', env={'A': 'x y'}); a.wait()") == "3\n"
    assert shown("a.read()") == "x y\n/\n[exit 3]\n"
    assert shown("b = bg('sleep 30'); b.poll(), b.wait(timeout='0.1')") == "(None, None)\n"
    assert shown("b.kill(); b.done") == "True\n"
    code = "c, d = bg('true'), bg('true'); wait([c, (d,)], timeout='5'); c.done, d.done"
    assert shown(code) == "(True, True)\n"
    assert shown("e = bg('sleep 30'); wait([]); e.done") == "False\n"
    assert "wait() takes jobs, not 5; pass seconds as timeout=5" in shown("wait(e, 5)")
    assert "cwd and env are for commands" in shown("async def f(): pass\nbg(f(), cwd='/')")
    assert "job.wait() would block the event loop" in shown("async def g(): e.wait()\nawait g()")
    assert shown("e.kill()") == ""


def test_a_job_read_returns_the_rest_next_time(worker: Worker):
    start = f"j = bg('head -c {CAPTURE_BYTES + 10} /dev/zero')\nwait(j)\n"
    code = start + "len(j.read().stdout), len(j.read().stdout)"
    assert call(worker, code, 30).output == f"({CAPTURE_BYTES}, 10)\n"


def run_all(tmp_path: Path, *codes: str):
    with session(tmp_path / "workspace") as worker:
        return [call(worker, code) for code in codes]


SHADOW = "def sh(cmd): return 'mine'"


def test_replacing_a_builtin_helper_is_pointed_out_twice(tmp_path: Path):
    results = run_all(tmp_path, SHADOW, "print(sh('x'))", SHADOW, SHADOW, "del sh\nsh('echo real')")
    [line] = results[0].reminders
    assert line.startswith(
        "already a builtin helper, and del brings it back: sh: Run `cmd` with a fresh bash"
    )
    assert results[0].message.endswith(f"\n[{line}]")
    assert results[1].output == "mine\n"
    assert [len(result.reminders) for result in results] == [1, 0, 1, 0, 0]
    assert results[4].output == "real\n"


def test_every_helper_has_a_description(tmp_path: Path):
    names = ("sh", "ash", "bg", "wait")
    [result] = run_all(tmp_path, " = ".join(names) + " = 1")
    [line] = result.reminders
    described = line.partition("back: ")[2].split("; ")
    assert [part.partition(": ")[0] for part in described] == list(names)
    assert all(part.partition(": ")[2] for part in described)


DEFINE = "def total(items, start=0):\n    return sum(items, start)"


def test_the_same_function_again_is_pointed_out_twice(tmp_path: Path):
    commented = DEFINE.replace("\n", "  # add\n")
    results = run_all(tmp_path, DEFINE, commented + "\ntotal([1])", DEFINE, DEFINE)
    line = "still defined from an earlier call with the same code: total"
    assert [result.reminders for result in results] == [(), (line,), (line,), ()]
    assert results[1].output == "1\n"


@pytest.mark.parametrize(
    "codes",
    [
        pytest.param((DEFINE, DEFINE.replace("start)", "start) + 1")), id="edited"),
        pytest.param((DEFINE, "del total", DEFINE), id="deleted"),
        pytest.param((DEFINE, "total = 3", DEFINE), id="rebound"),
        pytest.param((DEFINE, "1 / 0\n" + DEFINE), id="failed-before"),
        pytest.param((DEFINE, DEFINE + "\n)"), id="syntax-error"),
        pytest.param(
            ("token = 1\ndef f(t=token): return t", "def f(t=token): return t"), id="computed-default"
        ),
        pytest.param(("import json", "import json"), id="import"),
        pytest.param(("def f(sh, bg=1):\n    wait = 2\n    return sh", "[sh for sh in ()]"), id="local-name"),
        pytest.param(("sh = sh",), id="same-helper"),
        pytest.param(("def f(): pass\nglobals()[1] = 2", "x = 1"), id="odd-key"),
    ],
)
def test_ordinary_code_gets_no_reminder(tmp_path: Path, codes: tuple[str, ...]):
    assert [result.reminders for result in run_all(tmp_path, *codes)] == [()] * len(codes)


def test_a_failed_or_stopped_call_reports_what_it_bound(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        failed = call(worker, SHADOW + "\n1 / 0")
        _ = call(worker, DEFINE)
        stopped = worker(Script(timeout=1, code=DEFINE + "\nimport time; time.sleep(30)"))
    assert (failed.exit_code, len(failed.reminders)) == (1, 1)
    assert (stopped.exit_code, len(stopped.reminders)) == (1, 1)


def test_endless_output_stops_at_the_limit(tmp_path: Path):
    """The limit is lowered inside the interpreter, where both checks read it."""
    lowered = """import sys
for name in ('capture', 'jobs'):
    module = sys.modules[f'mcnulty.kernel.{name}']
    module.SAVED_BYTES = 100_000
module.CHECK_SECONDS = 0.05"""
    workspace = tmp_path / "workspace"
    with session(workspace) as worker:
        _ = call(worker, lowered)
        printed = call(worker, "print('x' * 1_000_000)")
        assert "the first 1 GiB of it are in" in printed.output
        assert (workspace / "calls/0002.out").stat().st_size <= 100_000
        job = call(worker, "job = bg('yes'); wait(job, timeout=10); job.status()")
        assert "cancelled" in job.output, job.output
        assert "printed more than its files may hold" in call(worker, "job.read().stderr").output


def test_an_error_with_a_broken_class_stays_in_its_call(worker: Worker):
    code = """class Broken(AttributeError):
    @property
    def __class__(self): raise ValueError
raise Broken"""
    assert call(worker, code).exit_code == 1
    assert call(worker, "print(6 * 7)").output == "42\n"


def test_a_regex_that_never_ends_is_stopped(worker: Worker):
    """The regex engine holds the interpreter lock, so the watchdog's thread cannot run."""
    stopped = call(worker, "import re\nre.match(r'(a+)+$', 'a' * 60 + 'b')", 1)
    assert "stopped after 1 seconds" in stopped.output
    assert call(worker, "print(6 * 7)").output == "42\n"


def test_a_stop_as_the_call_ends_stays_in_that_call(tmp_path: Path):
    """The hook holds the end of the call until the stop signal arrives there."""
    code = """import sys, time
def hold(frame, event, arg):
    if event == 'call' and frame.f_code.co_name == 'disarm':
        sys.setprofile(None)
        time.sleep(5)
sys.setprofile(hold)"""
    with session(tmp_path / "workspace") as worker:
        assert "stopped after 1 seconds" in call(worker, code, 1).output
        # A watch left armed would signal again within REPEAT_SECONDS and end the interpreter.
        assert call(worker, "import time\ntime.sleep(2.5)\n6 * 7").output == "42\n"


def test_a_job_can_wait_for_all_other_tasks(tmp_path: Path):
    """The kernel adds no task of its own to the model's loop, which such a job would wait for."""
    code = """import asyncio
async def main():
    task = asyncio.create_task(asyncio.sleep(0.1, "slept"))
    return await asyncio.gather(*asyncio.all_tasks() - {asyncio.current_task()})
job = bg(main())
wait(job, timeout=5)
job.done and job.result()"""
    with session(tmp_path / "workspace") as worker:
        assert "['slept']" in call(worker, code).output
