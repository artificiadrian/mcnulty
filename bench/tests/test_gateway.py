"""The package gateway, against a made-up PyPI on this machine."""

import json
from collections.abc import Generator
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import ClassVar, final, override

import pytest

from bench.capture.events import Package
from bench.gateway import server
from bench.gateway.server import FILE_HOST, INDEX_HOST, NOTICE, Gateway

WHEEL = "/packages/ab/cd/shape_kit-1.2-py3-none-any.whl"
PAGE = json.dumps({"files": [{"url": f"https://{FILE_HOST}{WHEEL}", "hashes": {"sha256": "aa"}}]})
JSON_INDEX = "application/vnd.pypi.simple.v1+json"


@final
class PyPI(BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, dict[str, str]]]] = []

    def do_GET(self):
        self.seen.append((self.path, {name.lower(): value for name, value in self.headers.items()}))
        found = {"/simple/shape-kit/": PAGE.encode(), WHEEL: b"x" * 100, f"{WHEEL}.metadata": b"Name: x"}
        if self.path == "/packages/moved.whl":
            self.send_response(302)
            self.send_header("Location", "http://example.com/")
            body = b""
        else:
            body = found.get(self.path, b"")
            self.send_response(200 if body else 404)
        cut = self.path == "/packages/cut.whl"
        self.send_header("Content-Type", self.headers["Accept"])
        self.send_header("Content-Length", str(len(body) + cut))
        self.end_headers()
        _ = self.wfile.write(body)

    @override
    def log_message(self, format: str, *args: object):
        return


@pytest.fixture
def hosts():
    """The hosts that the gateway asked for."""
    return list[str]()


@pytest.fixture
def gateway(hosts: list[str]) -> Generator[Gateway]:
    PyPI.seen.clear()
    with ThreadingHTTPServer(("127.0.0.1", 0), PyPI) as pypi:

        def connect(host: str):
            hosts.append(host)
            return HTTPConnection("127.0.0.1", pypi.server_port, timeout=5)

        with Gateway(("127.0.0.1", 0), connect) as running:
            for each in (pypi, running):
                Thread(target=each.serve_forever, args=(0.01,), daemon=True).start()
            yield running
            for each in (running, pypi):
                each.shutdown()


def ask(gateway: Gateway, path: str, method: str = "GET", **headers: str):
    client = HTTPConnection("127.0.0.1", gateway.server_port, timeout=5)
    client.request(method, path, headers=headers)
    with client.getresponse() as response:
        return response.status, response.reason, response.read()


def test_an_index_points_its_files_at_the_gateway(gateway: Gateway, hosts: list[str]):
    """Nothing that describes the harness's machine reaches PyPI."""
    private = {"User-Agent": "pip on a private machine", "Cookie": "private"}
    status, _, page = ask(gateway, "/simple/Shape_Kit/", Accept=JSON_INDEX, **private)
    assert status == 200
    [file] = json.loads(page)["files"]
    assert file == {"url": f"/files{WHEEL}", "hashes": {"sha256": "aa"}}
    assert hosts == [INDEX_HOST]
    [(path, headers)] = PyPI.seen
    assert (path, headers["accept"]) == ("/simple/shape-kit/", JSON_INDEX)
    assert "private" not in str(headers)


def test_a_downloaded_file_is_logged(gateway: Gateway, hosts: list[str], capfd: pytest.CaptureFixture[str]):
    assert ask(gateway, f"/files{WHEEL}.metadata")[2] == b"Name: x"
    assert ask(gateway, f"/files{WHEEL}")[2] == b"x" * 100
    assert set(hosts) == {FILE_HOST}
    gateway.shutdown()
    gateway.server_close()
    [line] = capfd.readouterr().out.splitlines()
    row = Package.model_validate_json(line)
    assert (row.file, row.size) == ("shape_kit-1.2-py3-none-any.whl", 100)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/"),
        ("GET", "/simple/"),
        ("GET", "/simple/a/../../pypi"),
        ("GET", "/simple/a?x=1"),
        ("GET", "/files/other/a.whl"),
        ("GET", "/files/packages/../a"),
        ("GET", "/files/packages/a?x"),
        ("GET", "http://example.com/"),
        ("GET", "//example.com/simple/a/"),
        ("POST", "/simple/shape-kit/"),
        ("CONNECT", "example.com:443"),
    ],
)
def test_anything_else_never_leaves(gateway: Gateway, hosts: list[str], method: str, path: str):
    status, reason, _ = ask(gateway, path, method)
    assert (status, reason) == (404, NOTICE)
    assert not hosts


def test_a_redirect_or_a_missing_package_is_an_error(gateway: Gateway, hosts: list[str]):
    assert ask(gateway, "/files/packages/moved.whl")[:2] == (502, "PyPI answered with HTTP 302")
    assert ask(gateway, "/simple/unknown/")[:2] == (404, "PyPI answered with HTTP 404")
    assert len(hosts) == 2


def test_a_run_has_a_download_limit(gateway: Gateway, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gateway, "_left", 150)
    assert ask(gateway, f"/files{WHEEL}")[0] == 200
    status, reason, _ = ask(gateway, f"/files{WHEEL}")
    assert (status, reason) == (403, "a run may download at most 1000 MB of packages")
    assert ask(gateway, "/simple/shape-kit/")[0] == 200


def test_no_answer_from_pypi_is_an_error_the_agent_can_read(gateway: Gateway):
    gateway.connect = lambda _host: HTTPConnection("127.0.0.1", 1, timeout=1)
    assert ask(gateway, "/simple/shape-kit/")[:2] == (502, "PyPI could not be reached")


def test_the_server_needs_nothing_of_bench():
    """Its image holds only this file."""
    assert server.__file__
    with open(server.__file__, encoding="utf-8") as source:
        assert "from bench" not in source.read()
