"""Synthetic load probe. Run explicitly with pytest -qs tests/proxy/bursts.py on a POSIX host."""

import json
import os
import socket
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler
from io import StringIO
from pathlib import Path
from threading import Event, Thread, active_count
from time import monotonic, sleep
from typing import override
from urllib.parse import urlsplit

import pytest
from mcnulty.providers.openai.provider import PROVIDER as OPENAI
from test_proxy import RESPONSE, post, serve

from bench.capture.model_events import ModelStream
from bench.capture.timeline import Timeline
from bench.proxy import server
from bench.proxy.config import Route, Upstream
from bench.proxy.records import Row
from bench.results import ledger


def resources():
    rss = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(os.getpid())], check=True, text=True, capture_output=True
    ).stdout
    return active_count(), len(os.listdir("/dev/fd")), int(rss)


@pytest.mark.parametrize("trial", [1, 2])
@pytest.mark.parametrize("case", ["normal", "delay", "slow-client", "large", "blocked-log", "shutdown"])
def test_burst(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str, trial: int):
    release = Event()
    waiting = Event()
    waits: list[float] = []
    writes: list[float] = []
    count = 4 if case == "large" else 40
    body = json.dumps(RESPONSE | {"pad": "a" * (1024**2 if case == "large" else 0)}).encode()

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            _ = self.rfile.read(int(self.headers["Content-Length"]))
            start = monotonic()
            waiting.set()
            if case in {"delay", "shutdown"}:
                _ = release.wait(5)
            waits.append(monotonic() - start)
            self.send_response(200)
            self.end_headers()
            _ = self.wfile.write(body)

        @override
        def log_message(self, format: str, *args: object):
            return

    log = server.log

    def write(row: Row):
        start = monotonic()
        if case == "blocked-log":
            waiting.set()
            _ = release.wait(5)
        log(row)
        writes.append(monotonic() - start)

    monkeypatch.setattr(server, "log", write)
    peak = before = resources()
    stream = StringIO()
    with serve(Provider) as upstream, redirect_stdout(stream):
        target = Upstream(urlsplit(f"http://127.0.0.1:{upstream}/v1"), "test-key")
        routes = {"/openai/v1/responses": Route(OPENAI, target)}
        budget = server.Budget(100_000_000)
        with server.ProxyServer(("127.0.0.1", 0), routes, "run-token", budget) as listener:
            port = listener.server_port
            thread = Thread(target=listener.serve_forever, args=(0.01,))
            thread.start()

            def request():
                try:
                    if case == "slow-client":
                        with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
                            client.sendall(b"POST / HTTP/1.1\r\n")
                            waiting.set()
                            _ = release.wait(5)
                            client.shutdown(socket.SHUT_WR)
                            return "rejected" if b"503" in client.recv(256) else "closed"
                    return str(post(port, retry=True)[0])
                except TimeoutError:
                    return "timeout"
                except OSError, HTTPException:
                    return "closed"

            with ThreadPoolExecutor(max_workers=count) as clients:
                calls = [clients.submit(request) for _ in range(count)]
                try:
                    assert waiting.wait(5)
                    for _ in range(10):
                        peak = tuple(map(max, peak, resources(), strict=True))
                        sleep(0.01)
                    if case == "shutdown":
                        listener.shutdown()
                    assert len(listener.active) <= server.MAX_CLIENTS
                    pending = sum(not call.done() for call in calls)
                    peak = tuple(map(max, peak, resources(), strict=True))
                finally:
                    release.set()
                    for call in calls:
                        _ = call.result()
                    listener.shutdown()
                    thread.join()
                outcomes = Counter(call.result() for call in calls)
    after = resources()
    rows = stream.getvalue().splitlines()
    timeline = Timeline(tmp_path / "events.jsonl")
    project = ModelStream(timeline, "")
    for row in rows:
        project(row)
    events = timeline.path.read_text(encoding="utf-8").splitlines() if rows else []
    turns = Counter(json.loads(event)["kind"] for event in events)
    assert turns["asked"] == turns["replied"] == outcomes["200"]
    assert ledger(rows, projected=project.lines).count == project.lines
    if case != "slow-client":
        assert outcomes["200"] + outcomes["503"] == count
    print(
        case,
        trial,
        count,
        dict(outcomes),
        pending,
        turns["asked"],
        round(max(waits, default=0) * 1000),
        round(max(writes, default=0) * 1000),
        before,
        peak,
        after,
    )
