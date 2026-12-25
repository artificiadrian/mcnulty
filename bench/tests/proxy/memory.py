"""Isolated proxy memory probe. Run explicitly with pytest -qs tests/proxy/memory.py."""

import gc
import json
import os
import socket
import subprocess
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from io import StringIO
from multiprocessing import get_context
from multiprocessing.connection import Connection
from pathlib import Path
from threading import Barrier, active_count
from typing import override
from urllib.parse import urlsplit

import pytest
from mcnulty.providers.openai.provider import PROVIDER as OPENAI
from test_proxy import RESPONSE, post, serve

from bench.proxy.budget import Budget
from bench.proxy.config import Route, Upstream
from bench.proxy.server import ProxyServer


def resources():
    rss = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(os.getpid())], check=True, text=True, capture_output=True
    ).stdout
    return active_count(), len(os.listdir("/dev/fd")), int(rss)


CLIENTS = 4
BATCH_SIZE = 8 * CLIENTS
BATCHES = 16
PADDING = 1024**2


def measure_proxy(upstream: int, samples: Connection, refused: int):
    target = Upstream(urlsplit(f"http://127.0.0.1:{upstream}/v1"), "test-key")
    budget = Budget(100_000_000)
    # Exercise serialization and flushing without retaining the log in the measured process.
    with (
        Path(os.devnull).open("w", encoding="utf-8") as sink,
        redirect_stdout(sink),
        redirect_stderr(StringIO()) as errors,
        ProxyServer(
            ("127.0.0.1", 0), {"/openai/v1/responses": Route(OPENAI, target)}, "run-token", budget
        ) as listener,
    ):
        samples.send(listener.server_port)
        tracemalloc.start()
        for _ in range(BATCHES):
            for _ in range(BATCH_SIZE + refused):
                listener.handle_request()
            assert listener.drain(5)
            assert not errors.getvalue()
            live, peak = tracemalloc.get_traced_memory()
            _ = gc.collect()
            retained, _ = tracemalloc.get_traced_memory()
            samples.send((live, peak, retained, resources()))
            tracemalloc.reset_peak()


def raw_request(port: int, body: bytes, length: int, status: int | None):
    headers = {"Authorization": "Bearer run-token", "Content-Length": str(length)}
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as client:
        client.request("POST", "/openai/v1/responses", body, headers)
        if status is not None:
            assert client.sock
            _ = client.sock.shutdown(socket.SHUT_WR)
            with client.getresponse() as response:
                assert response.status == status
                _ = response.read()


@pytest.mark.parametrize(("large_requests", "send_length"), [(False, True), (False, False), (True, True)])
def test_large_bodies(large_requests: bool, send_length: bool):
    pad = "a" * PADDING
    body = json.dumps(RESPONSE if large_requests else RESPONSE | {"pad": pad}).encode()
    waiting = Barrier(CLIENTS, timeout=5)

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            if large_requests:
                assert len(data) > PADDING
                _ = waiting.wait()
            self.send_response(200)
            if send_length:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            _ = self.wfile.write(body)

        @override
        def log_message(self, format: str, *args: object):
            return

    def request(port: int):
        status, reply = post(port, instructions=pad) if large_requests else post(port)
        assert status == 200
        if not large_requests:
            assert len(reply["pad"]) == PADDING

    valid = json.dumps({"model": "gpt-6-luna", "instructions": pad}).encode()
    unknown = json.dumps({"model": "unknown", "instructions": pad}).encode()
    refused = (
        [
            (valid, len(valid) + 1, 400),
            (valid[:-1], len(valid) - 1, 400),
            (unknown, len(unknown), 403),
        ]
        if large_requests
        else []
    )
    context = get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    with reader, writer, serve(Provider) as upstream, ThreadPoolExecutor(CLIENTS) as clients:
        process = context.Process(target=measure_proxy, args=(upstream, writer, len(refused)))
        process.start()
        try:
            assert reader.poll(10)
            port = reader.recv()
            print(f"{large_requests=}, Content-Length={send_length}, {BATCH_SIZE} calls per batch")
            print("batch live_bytes peak_bytes retained_bytes (threads, descriptors, rss_KiB)")
            sizes: list[int] = []
            for batch in range(1, BATCHES + 1):
                if large_requests:
                    for data, length, status in refused:
                        raw_request(port, data, length, status)
                    # The client closes before the provider replies. Its charge must still settle.
                    raw_request(port, valid, len(valid), None)
                    _ = list(clients.map(request, [port] * (CLIENTS - 1)))
                count = BATCH_SIZE - CLIENTS if large_requests else BATCH_SIZE
                _ = list(clients.map(request, [port] * count))
                assert reader.poll(10)
                live, peak, retained, counts = reader.recv()
                print(batch, live, peak, retained, counts)
                # Allow space for parsing and serialization without reserving the body limit per client.
                assert peak < 8 * CLIENTS * PADDING
                sizes.append(retained)
            # After warmup, even one whole additional body would exceed this allowance.
            assert max(sizes) - sizes[0] < PADDING
            process.join(5)
            assert process.exitcode == 0
        finally:
            if process.is_alive():
                process.kill()
                process.join()
