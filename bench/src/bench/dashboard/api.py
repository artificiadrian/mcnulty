"""A local web page over the saved batches. It only reads, and only this machine can open it."""

import gc
import socket
import webbrowser
from pathlib import Path

import uvicorn
from litestar import Litestar, MediaType, get
from litestar.connection import ASGIConnection
from litestar.datastructures import CacheControlHeader, ResponseHeader, State
from litestar.exceptions import HTTPException, NotFoundException, PermissionDeniedException
from litestar.handlers import BaseRouteHandler
from litestar.params import FromPath, FromQuery
from litestar.response import File
from litestar.static_files import create_static_files_router  # pyright: ignore[reportUnknownVariableType]

from bench.dashboard.library import BatchDetail, BatchSummary, Library, RunDetail
from bench.dashboard.turns import Bodies, TurnDetail, bodies, show_turn
from bench.suites.base import task_id

GC_THRESHOLD = 100_000
PAGE = Path(__file__).parents[1] / "page"
# SvelteKit's page for every address: its router in the browser reads the rest of the address.
FALLBACK = "200.html"
PORT = 8321
# A task id is a suite and a name, and some suites add a variant, so each run address comes in two lengths.
TASK = "/api/batches/{name:str}/runs/{suite:str}/{task:str}"
HEADERS = [
    # The page itself names the scripts it allows, since only its build knows them.
    ResponseHeader(name="Content-Security-Policy", value="frame-ancestors 'none'"),
    ResponseHeader(name="X-Content-Type-Options", value="nosniff"),
    ResponseHeader(name="Cache-Control", value="no-cache"),
]


def found[T](data: T | None) -> T:
    if data is None:
        raise NotFoundException
    return data


def local(connection: ASGIConnection[BaseRouteHandler, object, object, State], _: BaseRouteHandler):
    """Refuses a request for a host name that another site could own.

    Another site could point its own name at this address and read the runs from the browser.
    Browsers resolve every name under .localhost to this machine themselves, so no site owns one.
    Litestar's own allowed hosts check compares the port too, so it refuses localhost:8321.
    """
    host = connection.headers.get("host", "").rsplit(":", 1)[0].lower()
    if host not in ("127.0.0.1", "localhost") and not host.endswith(".localhost"):
        raise PermissionDeniedException


def make_app(runs: Path):
    library = Library(runs)

    @get("/api/batches", sync_to_thread=True)
    def batches() -> list[BatchSummary]:
        return list(library.batches())

    @get("/api/batches/{name:str}", sync_to_thread=True)
    def batch(name: FromPath[str], against: FromQuery[str | None] = None) -> BatchDetail:
        return found(library.batch(name, against))

    def paths(rest: str):
        return [f"{TASK}/{rest}", f"{TASK}/{{variant:str}}/{rest}"]

    @get(paths("{attempt:int}"), sync_to_thread=True)
    def run(
        name: FromPath[str],
        suite: FromPath[str],
        task: FromPath[str],
        attempt: FromPath[int],
        variant: FromPath[str] = "",
    ) -> RunDetail:
        return found(library.run(name, task_id(suite, task, variant), attempt))

    def current(name: str, task: str, attempt: int, number: int, revision: str):
        turn = found(library.find_turn(name, task, attempt, number, revision))
        if turn.revision != revision:
            raise HTTPException(status_code=409, detail="Turn changed")
        return turn

    @get(paths("{attempt:int}/turns/{number:int}"), sync_to_thread=True)
    def turn(
        name: FromPath[str],
        suite: FromPath[str],
        task: FromPath[str],
        attempt: FromPath[int],
        number: FromPath[int],
        revision: FromQuery[str],
        variant: FromPath[str] = "",
        first: FromQuery[int] = 0,
        limit: FromQuery[int | None] = None,
        errors: FromQuery[bool] = False,
    ) -> TurnDetail:
        if first < 0 or (limit is not None and limit < 1):
            raise HTTPException(status_code=400, detail="Invalid request range")
        turn = current(name, task_id(suite, task, variant), attempt, number, revision)
        return show_turn(turn, first=first, limit=limit, only_errors=errors)

    @get(paths("{attempt:int}/turns/{number:int}/requests/{index:int}"), sync_to_thread=True)
    def request(
        name: FromPath[str],
        suite: FromPath[str],
        task: FromPath[str],
        attempt: FromPath[int],
        number: FromPath[int],
        revision: FromQuery[str],
        index: FromPath[int],
        variant: FromPath[str] = "",
    ) -> Bodies:
        turn = current(name, task_id(suite, task, variant), attempt, number, revision)
        return found(bodies(turn, index))

    # Every other address is the page's own. It never reaches a file of a run.
    @get(["/", "/{path:path}"])
    async def page() -> File:
        return File(PAGE / FALLBACK, content_disposition_type="inline", media_type=MediaType.HTML)

    return Litestar(
        [
            batches,
            batch,
            run,
            turn,
            request,
            page,
            # After a new build, an old tab asks for scripts that are gone. They must fail as missing.
            # This router skips the app's headers; an open tab finds a new build through _app/version.json.
            create_static_files_router(
                "/_app", directories=[PAGE / "_app"], cache_control=CacheControlHeader(no_cache=True)
            ),
        ],
        guards=[local],
        response_headers=HEADERS,
    )


def watch(runs: Path, port: int, *, browser: bool):
    if not (PAGE / FALLBACK).is_file():
        return "The page is not built yet. Run: pnpm --dir dashboard install && pnpm --dir dashboard build"
    listener = socket.socket()
    # Without this, the port stays taken for a minute after the last server stops.
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind(("127.0.0.1", port))
    except OSError as error:
        listener.close()
        return f"Cannot listen on port {port}: {error.strerror}. Choose another with --port."
    # The default rescans a timeline many times while it loads, which doubles the time.
    gc.set_threshold(GC_THRESHOLD)
    # The page asks every second, so requests stay out of the log.
    server = uvicorn.Server(uvicorn.Config(make_app(runs), log_level="warning", access_log=False))
    url = f"http://localhost:{listener.getsockname()[1]}"
    print(f"{url}\nCtrl-C stops it.", flush=True)
    if browser:
        _ = webbrowser.open(url)
    server.run(sockets=[listener])
    return None
