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
    "crash": "os._exit(5)",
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
    browser = playwright.firefox.launch()
    page = browser.new_page()
    titles = set()
    for host in ('app', 'web'):
        page.goto(f'http://{host}:{server.server_port}/')
        titles.add(page.title())
    print(*titles)
    browser.close()
server.shutdown()""",
}


def call(code: str) -> dict[str, object]:
    return {"output": [CALL | {"arguments": json.dumps({"code": code, "timeout": None})}]}


if __name__ == "__main__":
    os.environ["OPENAI_API_KEY"] = "fixture"
    task = Path("/task/instructions.md").read_text(encoding="utf-8")
    replies = openai_client(call(CHECK), call(SECOND[task]), {"output": [MESSAGE]})
    with patch.object(openai, "OpenAI", return_value=replies):
        cli.main()
