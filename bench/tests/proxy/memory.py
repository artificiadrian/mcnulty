"""Isolated proxy memory probe. Run explicitly with pytest -qs tests/proxy/memory.py."""

import gc
import json
import os
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler
from multiprocessing import get_context
from multiprocessing.connection import Connection
from pathlib import Path
from typing import override
from urllib.parse import urlsplit

import pytest
from bursts import resources
from catalog import ProviderName
from test_proxy import RESPONSE, RESPONSE_COST, post, serve

from bench.proxy.config import Upstream
from bench.proxy.server import Budget, ProxyServer, handler

CLIENTS = 4
BATCH_SIZE = 8 * CLIENTS
BATCHES = 16
PADDING = 1024**2


def measure_proxy(upstream: int, samples: Connection):
    target = Upstream(urlsplit(f"http://127.0.0.1:{upstream}/v1"), "test-key")
    budget = Budget(100_000_000)
    proxy = handler({ProviderName.OPENAI: target}, "run-token", budget)
    # Exercise serialization and flushing without retaining the log in the measured process.
    with (
        Path(os.devnull).open("w", encoding="utf-8") as sink,
        redirect_stdout(sink),
        ProxyServer(("127.0.0.1", 0), proxy) as listener,
    ):
        samples.send(listener.server_port)
        tracemalloc.start()
        for batch in range(1, BATCHES + 1):
            for _ in range(BATCH_SIZE):
                listener.handle_request()
            assert listener.drain(5)
            assert budget.spent == batch * BATCH_SIZE * RESPONSE_COST
            live, peak = tracemalloc.get_traced_memory()
            gc.collect()
            retained, _ = tracemalloc.get_traced_memory()
            samples.send((live, peak, retained, resources()))
            tracemalloc.reset_peak()


@pytest.mark.parametrize("send_length", [True, False])
def test_large_replies(send_length: bool):
    body = json.dumps(RESPONSE | {"pad": "a" * PADDING}).encode()

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            if send_length:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        @override
        def log_message(self, format: str, *args: object):
            return

    def request(port: int):
        status, reply = post(port)
        assert status == 200
        assert len(reply["pad"]) == PADDING

    context = get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    with reader, writer, serve(Provider) as upstream, ThreadPoolExecutor(CLIENTS) as clients:
        process = context.Process(target=measure_proxy, args=(upstream, writer))
        process.start()
        try:
            assert reader.poll(10)
            port = reader.recv()
            print(f"Content-Length={send_length}, {BATCH_SIZE} replies per batch")
            print("batch live_bytes peak_bytes retained_bytes (threads, descriptors, rss_KiB)")
            sizes: list[int] = []
            for batch in range(1, BATCHES + 1):
                list(clients.map(request, [port] * BATCH_SIZE))
                assert reader.poll(10)
                live, peak, retained, counts = reader.recv()
                print(batch, live, peak, retained, counts)
                # Allow space for parsing and serialization without reserving the reply limit per client.
                assert peak < 8 * CLIENTS * PADDING
                sizes.append(retained)
            # After warmup, even one whole additional response would exceed this allowance.
            assert max(sizes) - sizes[0] < PADDING
            process.join(5)
            assert process.exitcode == 0
        finally:
            if process.is_alive():
                process.kill()
                process.join()
