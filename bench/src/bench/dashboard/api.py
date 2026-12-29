"""A local web page over the saved batches. Only this machine can open it.

It changes nothing about a run, and only adds a `digest.json` to each finished attempt to open it faster.
"""

import gc
import logging
import socket
import sys
import webbrowser
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from traceback import extract_tb
from typing import Annotated

import uvicorn
from litestar import Litestar, MediaType, get
from litestar.connection import ASGIConnection
from litestar.datastructures import CacheControlHeader, ResponseHeader, State
from litestar.di import NamedDependency, Provide
from litestar.exceptions import HTTPException, NotFoundException, PermissionDeniedException
from litestar.handlers import BaseRouteHandler
from litestar.params import FromPath, FromQuery, QueryParameter
from litestar.response import File
from litestar.static_files import create_static_files_router  # pyright: ignore[reportUnknownVariableType]
from litestar.types import Scope

from bench.analysis.exchanges import (
    Bodies,
    CallbackList,
    RequestList,
    list_callbacks,
    open_requests,
    read_bodies,
)
from bench.analysis.groups import (
    CallbackPage,
    GroupPage,
    RequestPage,
    TurnGroups,
    group_turn,
    open_callbacks,
    open_group,
    open_many,
)
from bench.analysis.search import SearchResult, search
from bench.dashboard.library import (
    PATIENCE,
    AbsentError,
    BatchDetail,
    BatchSummary,
    Library,
    RevisionError,
    RunDetail,
)
from bench.dashboard.turns import TurnDetail, show_turn
from bench.suites.base import task_id
from bench.terminal.output import Console, Style
from bench.terminal.progress import displayed

logger = logging.getLogger(__name__)

GC_THRESHOLD = 100_000
SWITCH_SECONDS = 0.0001
# How many rows of a list a page gets unless it asks for another number.
PAGE_ROWS = 100
SEARCH_CHARACTERS = 1000
First = Annotated[int, QueryParameter(ge=0)]
Limit = Annotated[int, QueryParameter(ge=1, le=1000)]
PACKAGE = Path(__file__).parents[1]
PAGE = PACKAGE / "page"
# SvelteKit's page for every address: its router in the browser reads the rest of the address.
FALLBACK = "200.html"
HEADERS = [
    # The page itself names the scripts it allows, since only its build knows them.
    ResponseHeader(name="Content-Security-Policy", value="frame-ancestors 'none'"),
    ResponseHeader(name="X-Content-Type-Options", value="nosniff"),
    ResponseHeader(name="Cache-Control", value="no-cache"),
]


@dataclass(frozen=True, slots=True)
class RunAddress:
    batch: str
    task: str
    attempt: int


def run_paths(rest: str = ""):
    """A task id is a suite and a name, and some suites add a variant, so an address has two lengths."""
    task = "/api/batches/{name:str}/runs/{suite:str}/{task:str}"
    return [f"{task}/{{attempt:int}}{rest}", f"{task}/{{variant:str}}/{{attempt:int}}{rest}"]


def read_address(
    name: FromPath[str],
    suite: FromPath[str],
    task: FromPath[str],
    attempt: FromPath[int],
    variant: FromPath[str] = "",
):
    return RunAddress(name, task_id(suite, task, variant), attempt)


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


def crash_log():
    """Logs a mistake in Bench that made a request fail, once, because the page asks again every second."""
    told: set[tuple[type[Exception], str]] = set()

    def log(error: Exception, scope: Scope):
        if isinstance(error, HTTPException):
            # An answer, such as that a run does not exist.
            return
        frames = extract_tb(error.__traceback__)
        # The rest of the way leads through the web framework.
        own = [frame for frame in frames if Path(frame.filename).is_relative_to(PACKAGE)] or frames
        place = f"{own[-1].filename}:{own[-1].lineno}"
        if (type(error), place) not in told:
            told.add((type(error), place))
            logger.error("Bench could not answer %s: %r at %s", scope["path"], error, place)

    return log


def make_app(runs: Path, patience: float = PATIENCE):
    library = Library(runs, patience)

    @get("/api/batches", sync_to_thread=True)
    def batches() -> list[BatchSummary]:
        return list(library.batches())

    @get("/api/batches/{name:str}", sync_to_thread=True)
    def batch(name: FromPath[str], against: FromQuery[str | None] = None) -> BatchDetail:
        return found(library.batch(name, against))

    @get(run_paths(), sync_to_thread=True)
    def run(address: NamedDependency[RunAddress], since: FromQuery[str | None] = None) -> RunDetail:
        return found(library.run(address.batch, address.task, address.attempt, since))

    @contextmanager
    def opened(address: RunAddress, number: int, revision: str):
        try:
            with library.open_turn(address.batch, address.task, address.attempt, number, revision) as turn:
                yield turn
        except AbsentError as error:
            raise NotFoundException from error
        except RevisionError as error:
            raise HTTPException(status_code=409, detail="Turn changed") from error

    @get(run_paths("/turns/{number:int}"), sync_to_thread=True)
    def turn(
        address: NamedDependency[RunAddress],
        number: FromPath[int],
        revision: FromQuery[str],
    ) -> TurnDetail:
        with opened(address, number, revision) as shown:
            return show_turn(shown.database, shown.turn)

    @get(run_paths("/turns/{number:int}/requests"), sync_to_thread=True)
    def requests(
        address: NamedDependency[RunAddress],
        number: FromPath[int],
        revision: FromQuery[str],
        first: First = 0,
        limit: Limit = PAGE_ROWS,
        errors: FromQuery[bool] = False,
        at: FromQuery[int | None] = None,
    ) -> RequestList:
        with opened(address, number, revision) as shown:
            return found(
                open_requests(shown.database, shown.turn, first=first, limit=limit, only_errors=errors, at=at)
            )

    @get(run_paths("/turns/{number:int}/requests/{row:int}"), sync_to_thread=True)
    def request(
        address: NamedDependency[RunAddress],
        number: FromPath[int],
        row: FromPath[int],
        revision: FromQuery[str],
    ) -> Bodies:
        with opened(address, number, revision) as shown:
            return found(read_bodies(shown.database, shown.turn, row))

    @get(run_paths("/turns/{number:int}/groups"), sync_to_thread=True)
    def groups(
        address: NamedDependency[RunAddress], number: FromPath[int], revision: FromQuery[str]
    ) -> TurnGroups:
        with opened(address, number, revision) as shown:
            return group_turn(shown.database, shown.turn)

    @get(run_paths("/turns/{number:int}/groups/{row:int}"), sync_to_thread=True)
    def group(
        address: NamedDependency[RunAddress],
        number: FromPath[int],
        row: FromPath[int],
        revision: FromQuery[str],
        first: First = 0,
        limit: Limit = PAGE_ROWS,
    ) -> RequestPage:
        with opened(address, number, revision) as shown:
            return found(open_group(shown.database, shown.turn, row, first=first, limit=limit))

    @get(run_paths("/turns/{number:int}/many/{row:int}"), sync_to_thread=True)
    def many(
        address: NamedDependency[RunAddress],
        number: FromPath[int],
        row: FromPath[int],
        revision: FromQuery[str],
        first: First = 0,
        limit: Limit = PAGE_ROWS,
    ) -> GroupPage:
        with opened(address, number, revision) as shown:
            return found(open_many(shown.database, shown.turn, row, first=first, limit=limit))

    @get(run_paths("/turns/{number:int}/callbacks"), sync_to_thread=True)
    def callbacks(
        address: NamedDependency[RunAddress],
        number: FromPath[int],
        revision: FromQuery[str],
        first: First = 0,
        limit: Limit = PAGE_ROWS,
        at: FromQuery[int | None] = None,
    ) -> CallbackList:
        with opened(address, number, revision) as shown:
            return found(list_callbacks(shown.database, shown.turn, first=first, limit=limit, at=at))

    @get(run_paths("/turns/{number:int}/callbacks/{row:int}"), sync_to_thread=True)
    def callback_group(
        address: NamedDependency[RunAddress],
        number: FromPath[int],
        row: FromPath[int],
        revision: FromQuery[str],
        first: First = 0,
        limit: Limit = PAGE_ROWS,
    ) -> CallbackPage:
        with opened(address, number, revision) as shown:
            return found(open_callbacks(shown.database, shown.turn, row, first=first, limit=limit))

    @get(run_paths("/search"), sync_to_thread=True)
    def find(
        address: NamedDependency[RunAddress],
        text: Annotated[str, QueryParameter(min_length=1, max_length=SEARCH_CHARACTERS)],
    ) -> SearchResult:
        try:
            with library.open_run(address.batch, address.task, address.attempt) as database:
                return search(database, text)
        except AbsentError as error:
            raise NotFoundException from error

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
            requests,
            request,
            groups,
            group,
            many,
            callbacks,
            callback_group,
            find,
            page,
            # After a new build, an old tab asks for scripts that are gone. They must fail as missing.
            # This router skips the app's headers; an open tab finds a new build through _app/version.json.
            create_static_files_router(
                "/_app", directories=[PAGE / "_app"], cache_control=CacheControlHeader(no_cache=True)
            ),
        ],
        dependencies={"address": Provide(read_address, sync_to_thread=False)},
        guards=[local],
        after_exception=[crash_log()],
        # Its default would replace Bench's own log format.
        logging_config=None,
        response_headers=HEADERS,
    )


def watch(runs: Path, port: int, console: Console, *, browser: bool):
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
    # Every file that a request looks at makes it wait for a thread that reads a timeline, by default 5 ms.
    sys.setswitchinterval(SWITCH_SECONDS)
    # The page asks every second, so requests stay out of the log.
    server = uvicorn.Server(
        uvicorn.Config(make_app(runs), log_level="warning", log_config=None, access_log=False)
    )
    url = f"http://localhost:{listener.getsockname()[1]}"
    out, err = console.out, console.err
    parts = {"Dashboard": Style.BOLD, url: Style.CYAN}
    out.line(f"Dashboard  {url}" if out.terminal else url, parts=parts)
    err.line("Ctrl-C stops it.", style=Style.DIM)
    err.line()
    if browser:
        _ = webbrowser.open(url)
    try:
        with displayed(console):
            server.run(sockets=[listener])
    except KeyboardInterrupt:
        # The terminal has written `^C`.
        err.line()
        err.line("Dashboard stopped.", style=Style.DIM)
        raise
    return None
