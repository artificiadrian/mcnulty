import os
import shutil
import signal
import subprocess
from contextlib import suppress
from pathlib import Path

import pytest

from mcnulty.interpreter import tool
from mcnulty.interpreter import worker as worker_module
from mcnulty.interpreter.kernel import HEADER, OUTPUT_BYTES, STATE_CHARACTERS, decode_header
from mcnulty.interpreter.tool import Script
from mcnulty.interpreter.worker import SessionError, session


def test_output_length_fits_the_header():
    fields = (255, OUTPUT_BYTES + 1, 0)
    assert decode_header(HEADER.pack(*fields)) == fields
    with pytest.raises(ValueError, match="Short"):
        _ = decode_header(b"\x00")


def test_slow_reader_does_not_drop_buffered_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    child = """
import os, time
from mcnulty.interpreter import kernel
kernel.LINGER_SECONDS = 0.02
read = os.read
def delayed(*args):
    chunk = read(*args)
    time.sleep(0.15)
    return chunk
os.read = delayed
kernel.main()
"""
    monkeypatch.setattr(worker_module, "KERNEL", child)
    with session(tmp_path) as worker:
        result = worker(Script(code="print('ready')", timeout=2))
    assert result.output == "ready\n"
    assert (tmp_path / "calls/0001.out").read_bytes() == b"ready\n"


def test_failed_capture_never_reports_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    child = """
import io
from pathlib import Path
from mcnulty.interpreter import kernel
class Broken(io.BytesIO):
    def write(self, data):
        raise OSError("transcript write failed")
Path.open = lambda *args: Broken()
kernel.main()
"""
    monkeypatch.setattr(worker_module, "KERNEL", child)
    with session(tmp_path) as worker, pytest.raises(SessionError, match="interpreter"):
        _ = worker(Script(code="print('ready')", timeout=2))


@pytest.mark.parametrize("data", [b"\x00\x01", b"\x00\xff\xff\x00\x00"])
def test_broken_reply_header_stops_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bytes):
    child = f"import sys; sys.stdin.buffer.readline(); sys.stdout.buffer.write({data!r})"
    monkeypatch.setattr(worker_module, "KERNEL", child)
    with session(tmp_path) as worker, pytest.raises(SessionError, match="interpreter"):
        _ = worker(Script(code="pass", timeout=2))


def test_transcript_paths_and_exact_limit(tmp_path: Path):
    with session(tmp_path) as worker:
        for extra in range(3):
            length = OUTPUT_BYTES + extra
            result = worker(Script(code=f"print('z' * {length}, end='')", timeout=2))
            transcript = tmp_path / "calls" / f"{extra + 1:04d}.out"
            assert transcript.read_bytes() == b"z" * length
            assert result.output == "z" * OUTPUT_BYTES
            assert result.truncated == bool(extra)
            assert result.full == (transcript.resolve() if extra else None)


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


def test_saved_output_is_ready_while_the_pipe_is_open(tmp_path: Path):
    with session(tmp_path / "workspace") as worker:
        code = "import os; held = os.dup(1); print('ready')"
        result = worker(Script(timeout=None, code=code))
        saved = tmp_path / "workspace/calls/0001.out"
        assert result.output == "ready\n"
        assert saved.read_bytes() == b"ready\n"
    assert saved.read_bytes() == b"ready\n"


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
    monkeypatch.setattr(tool, "CALL_SECONDS", 1)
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
            assert "Processes started by this call were stopped." in result.output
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
        result = worker(Script(timeout=None, code=code))
        assert result.exit_code == 1
        assert "stopped after 1 seconds" in result.output
        assert worker(Script(timeout=None, code="print(value * 7)")).output == "42\n"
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
    monkeypatch.setattr(tool, "CALL_SECONDS", 1)
    with session(tmp_path / "workspace") as worker:
        longer = Script(code="import time; time.sleep(2); print('done')", timeout=5)
        assert worker(longer).output == "done\n"
        shorter = worker(Script(code="time.sleep(5)", timeout=1))
        assert "stopped after 1 seconds" in shorter.output
