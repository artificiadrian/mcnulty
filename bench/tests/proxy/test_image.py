"""Checks the packaged proxy on Docker's loopback."""

import json
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.docker
ROOT = Path(__file__).resolve().parents[3]

# Run the actual entry point in a child so SIGTERM exercises its normal shutdown path.
ROUND_TRIP = """
import os
import subprocess
import sys
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.util import find_spec
from threading import Thread

from bench.proxy.records import ROW, ProxyDiagnostics, RequestRow, ResponseRow, read_diagnostics

assert sys.flags.isolated
assert "bench.proxy.server" not in sys.modules
assert find_spec("bench.cli") is None


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        assert self.headers["Authorization"] == "Bearer synthetic-provider"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"output":[],"usage":{"input_tokens":1,"output_tokens":2}}')


with HTTPServer(("127.0.0.1", 0), Provider) as provider:
    thread = Thread(target=provider.handle_request, daemon=True)
    thread.start()
    env = dict(os.environ, OPENAI_BASE_URL=f"http://127.0.0.1:{provider.server_port}/v1",
               OPENAI_API_KEY="synthetic-provider", PROXY_TOKEN="synthetic-token", CENTS="1",
               PROXY_PORT="8000")
    with subprocess.Popen(sys.argv[1:], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proxy:
        try:
            client = HTTPConnection("127.0.0.1", 8000, timeout=5)
            for _ in range(100):
                try:
                    client.connect()
                    break
                except ConnectionRefusedError:
                    time.sleep(0.05)
            client.request("POST", "/openai/v1/responses", b'{"model":"gpt-6-luna"}',
                           {"Authorization": "Bearer synthetic-token"})
            with client.getresponse() as response:
                assert response.status == 200
                data = response.read()
            client.close()
        finally:
            proxy.terminate()
            output, diagnostics = proxy.communicate(timeout=10)
        assert proxy.returncode == 0
        report = read_diagnostics(diagnostics.decode())
        assert report == ProxyDiagnostics(capacity=0, log_unavailable=0, budget=0, probes=0)
        assert b"synthetic-" not in diagnostics
    thread.join(2)
    assert not thread.is_alive()
    first, second = [ROW.validate_json(line) for line in output.splitlines()]
    assert isinstance(first, RequestRow) and isinstance(second, ResponseRow)
    assert first.id == second.id == 1
    assert second.response.encoded() == data
    assert second.spent == second.cost == 1100
"""


def test_isolated_proxy_image():
    image = subprocess.run(
        ["docker", "build", "-q", "-f", "bench/proxy.Dockerfile", "."],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    entrypoint = json.loads(
        subprocess.run(
            ["docker", "image", "inspect", "-f", "{{json .Config.Entrypoint}}", image],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    assert "-I" in entrypoint
    _ = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--entrypoint",
            entrypoint[0],
            image,
            "-I",
            "-c",
            ROUND_TRIP,
            *entrypoint,
        ],
        check=True,
        text=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
