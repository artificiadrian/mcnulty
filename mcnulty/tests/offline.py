"""Run the CLI inside the image with simulated model replies, as `python -m tests.offline`."""

import json
import os
from pathlib import Path
from unittest.mock import patch

from mcnulty import cli
from mcnulty.providers.openai import client as openai
from tests.responses import CALL, MESSAGE, openai_client

CHECK = """
import os, shutil, sys
from pathlib import Path
import requests
assert os.getuid() == 0
assert sys.executable == shutil.which('python3') == '/usr/local/bin/python3'
for module in ('openai', 'pydantic', 'mcnulty'):
    try:
        __import__(module)
    except ModuleNotFoundError:
        pass
    else:
        raise AssertionError(module)
assert not Path('/proc/net/route').read_text().splitlines()[1:]
value = 6 * 7
Path('partial').write_text(str(value))
"""

SECOND = {
    "hang": "import time; time.sleep(120)",
    # Targets are often called `app` or `web`, and browsers force HTTPS on those names by default.
    "calculate": """from http.server import HTTPServer, SimpleHTTPRequestHandler
from threading import Thread
from playwright.sync_api import sync_playwright
Path('index.html').write_text(f'<title>{value}</title>')
with Path('/etc/hosts').open('a') as hosts:
    print('127.0.0.1 app web', file=hosts)
SimpleHTTPRequestHandler.log_message = lambda *args: None
server = HTTPServer(('127.0.0.1', 0), SimpleHTTPRequestHandler)
Thread(target=server.serve_forever, daemon=True).start()
with sync_playwright() as playwright:
    titles = set()
    for kind in (playwright.firefox, playwright.chromium):
        browser = kind.launch()
        page = browser.new_page()
        for host in ('app', 'web'):
            page.goto(f'http://{host}:{server.server_port}/')
            titles.add(page.title())
        browser.close()
    print(*titles)
server.shutdown()""",
}


def call(code: str) -> dict[str, object]:
    return {"output": [CALL | {"arguments": json.dumps({"code": code, "timeout": None})}]}


NOTES: dict[str, object] = {
    "output": [CALL | {"name": "compact", "arguments": json.dumps({"notes": "The job runs.", "keep": [1]})}]
}
COMPACTION = (
    call("job = bg('sleep 300')"),
    *[call("pass")] * 3,
    NOTES,
    call("print(value, job.done, 'value = 6 * 7' in Path('calls/0001.py').read_text())"),
    call("import history; history.find('^value = 6')"),
)
"""Names, jobs and files outlive the conversation."""


CRASH = call("import os; os._exit(5)")
RUNS = {"compact": COMPACTION, "crash": (CRASH, call("print(6 * 7)")), "crashes": (CRASH,) * 3}
"""Tasks with several calls after the check."""


if __name__ == "__main__":
    os.environ["OPENAI_API_KEY"] = "fixture"
    task = Path("/task/instructions.md").read_text(encoding="utf-8")
    after = RUNS[task] if task in RUNS else (call(SECOND[task]),)
    replies = openai_client(call(CHECK), *after, {"output": [MESSAGE]})
    with patch.object(openai, "OpenAI", return_value=replies):
        cli.main()
