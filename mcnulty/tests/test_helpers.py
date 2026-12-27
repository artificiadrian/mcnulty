"""What `sh`, `ash` and `bg` say about output and jobs that are not what they look like."""

import re
import signal
from pathlib import Path

import pytest

from mcnulty.agent import Worker
from mcnulty.kernel.capture import OUTPUT_BYTES
from mcnulty.kernel.shell import CAPTURE_BYTES
from mcnulty.tool import Script
from mcnulty.worker import session

KILLED = -signal.SIGKILL


@pytest.fixture
def worker(tmp_path: Path):
    with session(tmp_path / "workspace") as run:
        yield run


def call(worker: Worker, code: str, timeout: int = 20):
    return worker(Script(code=code, timeout=timeout))


@pytest.mark.parametrize(
    ("start", "output"),
    [("bg(command)", "job.read().stdout"), ("bg(ash(command))", "job.result().stdout")],
    ids=["bg", "ash"],
)
def test_a_job_keeps_the_folder_and_environment_of_its_start(
    worker: Worker, tmp_path: Path, start: str, output: str
):
    code = f"""import os
os.mkdir('first'); os.mkdir('second')
home, path, jobs = os.getcwd(), os.environ['PATH'], []
command = 'pwd -P; echo $WHO'
for turn in range(40):
    os.environ['PATH'] = path
    os.chdir(home + '/first'); os.environ['WHO'] = 'first'
    jobs.append({start})
    os.chdir(home + '/second'); os.environ['WHO'] = 'second'; os.environ['PATH'] = '/nowhere'
os.environ['PATH'] = path
wait(jobs, timeout=15)
{{{output} for job in jobs}}"""
    where = f"{(tmp_path / 'workspace/first').resolve()}\nfirst\n"
    assert call(worker, code).output == f"{{{where!r}}}\n"


def test_a_relative_folder_is_the_one_of_the_call(worker: Worker, tmp_path: Path):
    code = "import os\nos.mkdir('sub')\njob = bg('pwd -P', cwd='sub')\nos.chdir('/')\nwait(job)\njob.read()"
    assert call(worker, code).output == f"{(tmp_path / 'workspace/sub').resolve()}\n"


def test_a_search_in_cut_output_says_so(worker: Worker):
    found = call(worker, f"r = sh('head -c {CAPTURE_BYTES} /dev/zero; echo NEEDLE')\n'NEEDLE' in r")
    note = f"kept the first {CAPTURE_BYTES} bytes of each stream"
    line = f"[sh {note}: 'head -c {CAPTURE_BYTES} /dev/zero; echo NEEDLE']"
    assert found.exit_code == 0
    assert found.output == f"False\n{line}\n"


def test_incomplete_output_is_named_with_exit_status_0(worker: Worker):
    lingering = call(worker, "r = sh('(sleep 3; echo late) & echo now')\nprint(r.stdout)").output
    assert lingering.startswith("now\n\n[sh a process it started still writes; ")
    stopped = call(worker, "[sh('sleep 5', timeout=1)]").output
    assert stopped == f"[<Result exit {KILLED}, 0 B stdout, 0 B stderr; stopped after 1 seconds>]\n"
    many = call(
        worker, "for _ in range(4): sh('exit 3')\nfor _ in range(4): sh('sleep 5', timeout=0.1)\n0"
    ).output
    assert many.count("[sh stopped after 0.1 seconds; ") == many.count("[sh exit 3: ") == 3
    assert "[and 1 more incomplete commands]\n" in many
    assert "[and 1 more failed commands]\n" in many


def test_replaced_bytes_are_counted(worker: Worker):
    note = "replaced 2 bytes that were not UTF-8; "
    raw = r'printf "\\377\\376\\000A"'
    assert call(worker, f"sh('{raw}').note").output.startswith(
        f"'{note}for exact bytes, write to a file'\n[sh "
    )
    assert call(worker, f"r = await ash('{raw}')\nr.stdout").output.startswith(
        "'\ufffd\ufffd\\x00A'\n[sh replaced 2"
    )
    job = call(worker, f"job = bg('{raw}'); wait(job); job.read().note").output
    assert job.startswith(f"'{note}the exact bytes are in ")
    assert "bg/0001.out and .err'" in job
    assert call(worker, "sh('echo €').note, sh(\"printf '\\\\ufffd'\").note").output == "('', '')\n"


def test_a_character_split_by_the_limit_or_a_read_is_not_an_error(worker: Worker):
    cut = f"r = sh('head -c {CAPTURE_BYTES - 1} /dev/zero; printf €')\nlen(r.stdout), r.note"
    note = f"kept the first {CAPTURE_BYTES} bytes of each stream"
    assert f"({CAPTURE_BYTES - 1}, '{note}')" in call(worker, cut).output
    code = r"""import os, time
job = bg(r"printf '\342\202'; while [ ! -e go ]; do sleep 0.05; done; printf '\254'")
while not job.unread(): time.sleep(0.05)
first = job.read()
open('go', 'w').close()
wait(job)
first.stdout, first.note, job.read().stdout"""
    assert call(worker, code).output == "('', '', '€')\n"
    ends = call(worker, r"""job = bg(r"printf 'a\342'"); wait(job); r = job.read(); r.stdout, r.note[:15]""")
    assert ends.output == "('a\ufffd', 'replaced 1 byte')\n"


def test_bg_jobs_finds_a_job_again(worker: Worker):
    assert call(worker, "bg.jobs").output == "no jobs\n"
    assert "no job has the number 1; none started" in call(worker, "bg.jobs[1]").output
    _ = call(worker, "bg('sleep 60'); bg('exit 3'); wait(bg.jobs, first=True)")
    listed = call(worker, "bg.jobs").output
    assert re.fullmatch(r"1 'sleep 60' running for \d+ s\n2 'exit 3' exit 3\n", listed)
    assert call(worker, "bg.jobs[1].kill(); bg.jobs[1].done, len(bg.jobs)").output == "(True, 2)\n"
    assert "no job has the number 87; the jobs are 1, 2" in call(worker, "bg.jobs[87]").output
    assert "a job by its number as bg.jobs[1]" in call(worker, "wait(1)").output
    assert call(worker, "[job.number for job in bg.jobs]").output == "[1, 2]\n"


def test_many_jobs_hide_no_failure(worker: Worker):
    code = "bg('exit 7')\nfor n in range(150): bg(f'echo {n}; : some longer text to fill it')\nwait()"
    first = call(worker, code, 60).jobs
    assert first.startswith("1 'exit 7' exit 7; ")
    shown = first.count(" exit ")
    assert first.endswith(f"and {151 - shown} more in bg.jobs")
    second = call(worker, "bg.jobs")
    listed = second.output
    assert "1 'exit 7' exit 7\n" in listed
    assert "151 'echo 149" in listed
    assert re.search(r"\nand \d+ more; bg\.jobs\[n\] is the job with number n\n$", listed)
    assert len(listed.encode()) < OUTPUT_BYTES
    # Those that did not fit follow in the next replies, each once.
    numbers = re.findall(r"(\d+) 'echo", first + second.jobs)
    while line := call(worker, "pass").jobs:
        numbers += re.findall(r"(\d+) 'echo", line)
    assert sorted(map(int, numbers)) == list(range(2, 152))


def test_an_ended_command_never_looks_alive(worker: Worker):
    code = """import time
job = bg('echo out; sleep 60')
time.sleep(0.5)
running = job.poll(), job.wait(timeout=0.1), repr(job.read())
job.kill()
while job.poll() is None: time.sleep(0.05)
ended = job.poll(), job.returncode, job.wait(), repr(job.read())
running, ended"""
    alive = "(None, None, '<Result running, 4 B stdout, 0 B stderr>')"
    ended = f"({KILLED}, {KILLED}, {KILLED}, '<Result exit {KILLED}, 0 B stdout, 0 B stderr; cancelled>')"
    assert call(worker, code).output == f"({alive}, {ended})\n"
    assert call(worker, "job.read()").output == f"[cancelled; exit {KILLED}]\n"
    assert "CancelledError: job 1 was cancelled" in call(worker, "job.result()").output
    waiter = "async def waiter(): await job\nw = bg(waiter())\nwait(w)\nw"
    assert "failed: CancelledError: job 1 was cancelled" in call(worker, waiter).output


def test_a_coroutine_job_tells_its_states_apart(worker: Worker):
    code = """import asyncio
async def value(): return 5
async def bad(): raise ValueError('no')
fine, wrong, slow = bg(value()), bg(bad()), bg(asyncio.sleep(60))
wait(fine, wrong)
fine.wait(), fine.read(), slow.read(), wrong.read().note"""
    states = "<Result returned 5, 0 B stdout, 0 B stderr>, <Result running, 0 B stdout, 0 B stderr>"
    assert call(worker, code).output == f"(5, {states}, 'failed: ValueError: no')\n"
    assert "TimeoutError: job 3 still runs after 0.1 seconds" in call(worker, "slow.wait(timeout=0.1)").output
    assert call(worker, "wrong.wait()").output.endswith("ValueError: no\n")
    assert call(worker, "slow.cancel()\nslow.read()").output == "[cancelled]\n"
    assert "CancelledError: job 3 was cancelled" in call(worker, "slow.wait()").output
    assert call(worker, "[slow.read()]").output == "[<Result cancelled, 0 B stdout, 0 B stderr>]\n"
    for name in ("poll()", "returncode"):
        refused = call(worker, f"fine.{name}").output
        assert "use job.done, because only a command has an exit status" in refused


def test_a_read_says_when_more_is_waiting(worker: Worker):
    code = f"job = bg('head -c {CAPTURE_BYTES + 5000} /dev/zero')\nwait(job)"
    _ = call(worker, code)
    part = call(worker, "part = job.read()\npart.note")
    assert part.output == "'5 KB more to read; call read() again'\n"
    assert part.jobs.endswith("exit 0, 5 KB unread")
    rest = call(worker, "job.read().note")
    assert (rest.output, rest.jobs) == ("''\n", "")


def test_a_result_is_the_input_of_the_next_command(worker: Worker):
    assert call(worker, "sh('cat', input=sh('echo out; echo err >&2'))").output == "out\n"
    assert call(worker, "await ash('cat', input=sh('echo out'))").output == "out\n"


def test_bg_takes_the_arguments_its_description_names(worker: Worker):
    code = "job = bg(cmd='echo $A', env={'A': 1}, shell=True, text=True)\nwait(job)\njob.read()"
    assert call(worker, code).output == "1\n"
    helped = call(worker, "help(bg)").output
    assert "bg.jobs[87]" in helped
    assert "cmd:" in helped
    for name in ("sh", "ash", "bg", "wait"):
        assert not call(worker, f"help({name})").truncated


def test_await_sh_gives_its_result_at_the_top_level(worker: Worker):
    assert call(worker, "await sh('echo a')").output == "a\n"
    assert call(worker, "r = await sh('echo b')\nr.stdout").output == "'b\\n'\n"
    code = "async def f(): return await sh('touch ran')\nwait(job := bg(f()))\njob.result()"
    assert "use `await ash(cmd)`" in call(worker, code).output
    assert call(worker, "import os\nos.path.exists('ran')").output == "False\n"


def test_errors_name_what_works(worker: Worker):
    _ = call(worker, "job = bg('true')\nwait(job)")
    assert "write job.done" in call(worker, "job.done()").output
    assert "no attribute 'output'; use job.read()" in call(worker, "job.output").output
    assert "use result.splitlines()" in call(worker, "for line in sh('echo a'): pass").output


@pytest.mark.parametrize("helper", ["sh", "await ash"])
def test_every_mistake_is_named_before_anything_starts(worker: Worker, helper: str):
    arguments = "timeout='soon', cwd='nope', env={'A': None}, input=1, shell=False, text=False, bufsize=1"
    output = call(worker, f"{helper}([], {arguments})").output
    assert f"TypeError: {helper.removeprefix('await ')}() has 8 problems, so nothing ran:\n- " in output
    assert output.count("\n- ") == 8
    for part in (
        "bufsize",
        "shell=False",
        "text=False",
        "not []",
        "'soon'",
        "'nope' does not exist",
        "for A,",
    ):
        assert part in output
    assert "subprocess.py" not in output


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ("'true', cwd='nope'", "FileNotFoundError: cwd: the folder 'nope' does not exist"),
        ("'true', cwd='file'", "NotADirectoryError: cwd='file' is not a folder"),
        ("'true', cwd=3", "cwd takes the path of a folder, not 3"),
        ("'true', env='A=1'", "env takes a dict of variables, such as {'NAME': 'value'}, not 'A=1'"),
        ("'true', env={1: 'a'}", "env has names that are not valid for a variable: 1"),
        ("'true', env={'A': None, 'B': None}", "env has no value for A, B, only None"),
        ("'a\\0b'", "the command holds a NUL byte"),
        ("'true', executable='/bin/zsh'", "a command always runs in bash"),
        ("'true', stderr=subprocess.DEVNULL", "subprocess.STDOUT puts both into stdout"),
    ],
)
def test_a_wrong_argument_starts_nothing(worker: Worker, arguments: str, message: str):
    _ = call(worker, "import subprocess\nopen('file', 'w').close()")
    for helper in ("sh", "ash", "bg"):
        output = call(worker, f"{helper}({arguments})").output
        assert message in output
        assert "subprocess.py" not in output
    assert call(worker, "import os\nlen(bg.jobs), os.path.exists('bg')").output == "(0, False)\n"


def test_a_command_the_system_refuses_shows_no_internals(worker: Worker):
    output = call(worker, "sh('true ' + 'x' * 5_000_000)").output
    assert "RuntimeError: bash could not start: " in output
    assert "subprocess.py" not in output
    failed = call(worker, "job = bg('true ' + 'x' * 5_000_000)\nwait(job)\njob.read().note").output
    assert failed == "'failed: RuntimeError: bash could not start: Argument list too long'\n"


def test_a_deleted_current_folder_is_named(worker: Worker):
    code = "import os\nos.mkdir('gone'); os.chdir('gone'); os.rmdir('../gone')\nsh('true')"
    assert "the current folder no longer exists" in call(worker, code).output
    assert call(worker, "sh('pwd', cwd='/')").output == "/\n"


def test_a_failed_command_in_a_coroutine_job_reaches_its_log(worker: Worker):
    code = """async def work():
    await ash('echo oops >&2; exit 3')
    await ash('true')
job = bg(work())
wait(job)
job.read().stderr"""
    seen = call(worker, code)
    assert seen.output == "\"[sh exit 3: 'echo oops >&2; exit 3']\\n\"\n"


def test_stderr_can_go_into_stdout(worker: Worker):
    habits = "stdout=subprocess.PIPE, stderr=subprocess.STDOUT, executable='/bin/bash'"
    lines = "echo a; echo b >&2; echo c"
    code = f"import subprocess\nr = sh('{lines}', {habits})\nr.stdout, r.stderr"
    assert call(worker, code).output == "('a\\nb\\nc\\n', '')\n"
    job = f"job = bg('{lines}', {habits})\nwait(job)\nr = job.read()\nr.stdout, r.stderr"
    assert call(worker, job).output == "('a\\nb\\nc\\n', '')\n"
