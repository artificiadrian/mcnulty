import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from typing import IO

import pytest


@pytest.mark.parametrize("stop", [signal.SIGKILL, signal.SIGTERM, signal.SIGINT])
def test_interrupted_controller(tmp_path: Path, stop: signal.Signals):
    # Wait until the tool has written a file and is ready for interruption.
    code = """
import json, os, sys, time
from tests.responses import CALL, openai_client
from mcnulty import cli
from mcnulty.providers.openai import client as openai_client_module
from mcnulty.worker import session
from contextlib import contextmanager

@contextmanager
def ready(*args):
    with session(*args) as worker:
        def execute(script):
            result = worker(script)
            print('ready', flush=True)
            time.sleep(60)
            return result
        yield execute

call = CALL | dict(arguments=json.dumps(dict(code="open('partial', 'w').write('ok')", timeout=None)))
os.environ |= {"OPENAI_API_KEY": "fixture", "OPENAI_BASE_URL": "http://proxy.invalid/v1"}
openai_client_module.OpenAI = lambda **_kwargs: openai_client({"output":[call]})
cli.session = ready
cli.main()
"""
    prompt = tmp_path / "prompt"
    _ = prompt.write_text("test", encoding="utf-8")
    out = tmp_path / "out"
    args = [sys.executable, "-c", code, "--prompt", str(prompt), "--out", str(out)]
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as process:
        stream: IO[str] | None = process.stdout
        assert stream is not None
        assert stream.readline().strip() == "ready"
        process.send_signal(stop)
        assert process.wait(timeout=30) == (-signal.SIGKILL if stop == signal.SIGKILL else 130)

    events = [json.loads(row) for row in (out / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[2]["tokens"] == 110
    if stop == signal.SIGKILL:
        assert events[-1]["event"] == "response"
    else:
        assert events[-2]["output"] == "interrupted"
        assert events[-1]["reason"] == "cancelled"
    assert (out / "workspace/partial").read_text(encoding="utf-8") == "ok"


def test_a_reader_that_stops_early_leaves_a_completed_run(tmp_path: Path):
    code = """
from tests.responses import MESSAGE, openai_client
from mcnulty import cli
from mcnulty.providers.openai import client as openai_client_module
text = [dict(type="output_text", text="finding " * 100_000)]
openai_client_module.OpenAI = lambda **_kwargs: openai_client({"output": [MESSAGE | {"content": text}]})
cli.main()
"""
    args = [sys.executable, "-c", code, "test", "--out", str(tmp_path)]
    environment = os.environ | {"OPENAI_API_KEY": "fixture"}
    reader, writer = os.pipe()
    os.close(reader)
    try:
        ran = subprocess.run(
            args, stdout=writer, stderr=subprocess.PIPE, text=True, env=environment, check=False
        )
    finally:
        os.close(writer)
    assert ran.returncode == 0
    assert re.sub(r"\d:\d\d", "0:00", ran.stderr).splitlines()[1:] == [
        "  turn 1    0:00   <$0.0001   done",
        "",
        f"Report  {tmp_path / 'workspace/report.md'}",
        f"Trace   {tmp_path / 'trace.jsonl'}",
    ]
    assert (tmp_path / "stop_reason.txt").read_text(encoding="utf-8") == "completed\n"


def test_a_signal_during_cleanup_does_not_interrupt_it(tmp_path: Path):
    code = """
import time
from tests.responses import MESSAGE, openai_client
from mcnulty import cli, worker
from mcnulty.providers.openai import client as openai_client_module
stop_tree = worker.stop_tree

def slow_stop(root):
    print('cleaning', flush=True)
    time.sleep(1)
    stop_tree(root)
    print('stopped', flush=True)

worker.stop_tree = slow_stop
openai_client_module.OpenAI = lambda **_kwargs: openai_client({"output": [MESSAGE]})
cli.main()
"""
    args = [sys.executable, "-c", code, "test", "--out", str(tmp_path / "out")]
    environment = os.environ | {"OPENAI_API_KEY": "fixture"}
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True, env=environment) as process:
        stream: IO[str] | None = process.stdout
        assert stream is not None
        # The report ends without a line break.
        assert stream.readline() == "42cleaning\n"
        process.send_signal(signal.SIGTERM)
        assert stream.read() == "stopped\n"
        assert process.wait(timeout=30) == 0
