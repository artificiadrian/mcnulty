"""Package gateway: lets a harness install Python packages from PyPI and reaches nothing else.

Serves a package's list of files and the files themselves, whose links in the list it points at itself. Runs
alone in a container built from the `Dockerfile` beside it, so it uses only the standard library. Each
package file a harness downloads is logged to stdout as JSON.
"""

import json
import re
from collections.abc import Callable
from contextlib import closing, suppress
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from typing import final, override
from urllib.parse import unquote

PORT = 8080
INDEX_HOST = "pypi.org"
FILE_HOST = "files.pythonhosted.org"
INDEX_PATH = re.compile(r"/simple/([A-Za-z0-9._-]+)/?")
FILE_PATH = re.compile(r"/files(/packages(?:/[A-Za-z0-9_][A-Za-z0-9._+!%-]*)+)")
LIMIT_BYTES = 1_000_000_000
"""The most package files one run may download."""
SILENCE_SECONDS = 60
NOTICE = "Python package index for the agent running this task. Not part of the target."

type Connect = Callable[[str], HTTPConnection]


def connect(host: str) -> HTTPConnection:
    return HTTPSConnection(host, timeout=SILENCE_SECONDS)


@final
class Unavailable(Exception):
    """PyPI gave no usable answer. Holds the status for the harness."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@final
class Handler(BaseHTTPRequestHandler):
    server: Gateway  # pyright: ignore[reportIncompatibleVariableOverride] - only it uses this class
    timeout = SILENCE_SECONDS

    def do_GET(self):
        try:
            if match := INDEX_PATH.fullmatch(self.path):
                self.send_index(re.sub(r"[-_.]+", "-", match[1]).lower())
            elif match := FILE_PATH.fullmatch(self.path):
                self.send_file(match[1])
            else:
                self.send_error(404)
        except Unavailable as error:
            self.reply(error.status, str(error))
        except OSError, HTTPException:
            # The harness left, or PyPI stopped in the middle of a file, which the missing bytes show.
            self.close_connection = True

    def fetch(self, connection: HTTPConnection, path: str):
        """Ask PyPI. Nothing of the harness's request but `path` and the wanted format is passed on."""
        headers = {"User-Agent": "package-gateway", "Accept-Encoding": "identity"}
        try:
            connection.request("GET", path, headers=headers | {"Accept": self.headers.get("Accept", "*/*")})
            response = connection.getresponse()
        except (OSError, HTTPException, ValueError) as error:
            raise Unavailable(502, "PyPI could not be reached") from error
        if response.status != 200:
            status = 404 if response.status == 404 else 502
            raise Unavailable(status, f"PyPI answered with HTTP {response.status}")
        return response

    def start(self, response: HTTPResponse, size: int):
        self.send_response(200)
        self.send_header("Content-Type", response.getheader("Content-Type", "application/octet-stream"))
        self.send_header("Content-Length", str(size))
        self.end_headers()

    def send_index(self, package: str):
        with closing(self.server.connect(INDEX_HOST)) as connection:
            response = self.fetch(connection, f"/simple/{package}/")
            page = response.read().replace(f"https://{FILE_HOST}/".encode(), b"/files/")
            self.start(response, len(page))
            _ = self.wfile.write(page)

    def send_file(self, path: str):
        with closing(self.server.connect(FILE_HOST)) as connection:
            response = self.fetch(connection, path)
            size = response.length
            if size is None:
                raise Unavailable(502, "PyPI did not state the file's size")
            if not self.server.reserve(size):
                raise Unavailable(403, f"a run may download at most {LIMIT_BYTES // 10**6} MB of packages")
            self.start(response, size)
            sent = 0
            while chunk := response.read(64 * 1024):
                sent += self.wfile.write(chunk)
        # Installers also fetch a package's description on its own.
        if sent == size and not path.endswith(".metadata"):
            row = {
                "time": datetime.now(UTC).isoformat(),
                "file": unquote(path.rpartition("/")[2]),
                "size": size,
            }
            print(json.dumps(row), flush=True)

    def reply(self, status: int, text: str):
        body = f"{text}\n".encode()
        # pip and uv show the reason, not the body.
        self.send_response(status, text)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        with suppress(OSError):
            self.end_headers()
            if self.command != "HEAD":
                _ = self.wfile.write(body)

    @override
    def send_error(self, code: int, message: str | None = None, explain: str | None = None):
        """Answers every other path and method, and requests that are not proper HTTP."""
        self.reply(404, NOTICE)

    @override
    def version_string(self):
        return "package-gateway"

    @override
    def log_message(self, format: str, *args: object):
        return


@final
class Gateway(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], connect: Connect):
        super().__init__(address, Handler)
        self.connect = connect
        self._lock = Lock()
        self._left = LIMIT_BYTES

    def reserve(self, size: int):
        """Whether the run may still download this much. Counts it before the download, so files that are
        fetched at once cannot pass the limit together."""
        with self._lock:
            if size > self._left:
                return False
            self._left -= size
            return True


if __name__ == "__main__":
    with Gateway(("", PORT), connect) as server:
        server.serve_forever()
