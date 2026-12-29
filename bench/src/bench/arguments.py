"""What can be typed after `bench`: one record per command, beside the flags that fill it."""

from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Literal

from mcnulty.providers.base import Provider
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from bench import settings
from bench.saved.attempts import PositiveCount
from bench.saved.batches import Seconds
from bench.suites.suite import Checkout, Suite
from bench.terminal.parser import Parser


class Record(BaseModel, frozen=True, extra="forbid"):
    pass


class Fetch(Record, frozen=True):
    command: Literal["fetch"]
    suites: tuple[str, ...]


class List(Record, frozen=True):
    command: Literal["list"]
    patterns: tuple[str, ...]
    as_json: bool


class Up(Record, frozen=True):
    command: Literal["up"]
    task: str


class Down(Record, frozen=True):
    command: Literal["down"]
    patterns: tuple[str, ...]


class BatchOptions(Record, frozen=True):
    """The batch that `run` starts and `preview` describes."""

    patterns: tuple[str, ...]
    exclude: tuple[str, ...]
    repeat: PositiveCount
    image: str
    image_args: tuple[str, ...]
    """What followed `--`, for the image's command."""
    timeout: Seconds
    cents: PositiveCount
    runtime: str
    """Docker's default when empty."""
    name: str


class Run(BatchOptions, frozen=True):
    command: Literal["run"]


class Preview(BatchOptions, frozen=True):
    command: Literal["preview"]
    against: Path | None
    as_json: bool


class Continue(Record, frozen=True):
    command: Literal["continue"]
    batch: Path
    again: tuple[str, ...]


class Compare(Record, frozen=True):
    command: Literal["compare"]
    before: Path
    after: Path
    as_json: bool


class Watch(Record, frozen=True):
    command: Literal["watch"]
    port: int
    no_browser: bool


class Convert(Record, frozen=True):
    command: Literal["convert"]


class Proxy(Record, frozen=True):
    command: Literal["proxy"]
    network: str
    cents: PositiveCount


type Command = Annotated[
    Fetch | List | Up | Down | Run | Preview | Continue | Compare | Watch | Convert | Proxy,
    Field(discriminator="command"),
]
COMMAND = TypeAdapter[Command](Command)


TASKS = "task ids, suite names, or globs"


def add_json(parser: Parser):
    _ = parser.add_argument(
        "--json", dest="as_json", action="store_true", help="print one JSON document, described in README.md"
    )


def add_plan_options(options: Parser):
    _ = options.add_argument("patterns", nargs="+", metavar="TASK", help=TASKS)
    _ = options.add_argument(
        "--exclude", action="append", default=[], metavar="PATTERN", help="leave these tasks out; repeatable"
    )
    _ = options.add_argument(
        "--repeat", type=int, default=settings.REPEAT, help="runs per task (default %(default)s)"
    )
    _ = options.add_argument("--image", required=True, help="harness Docker image")
    _ = options.add_argument(
        "--timeout",
        type=float,
        default=settings.TIMEOUT_SECONDS,
        help="harness seconds per task (default %(default)g)",
    )
    _ = options.add_argument(
        "--cents",
        type=int,
        default=settings.CENTS,
        help="model spending limit per attempt, which one call can pass (default %(default)s)",
    )
    _ = options.add_argument(
        "--runtime", default="", help="Docker runtime for the harness container, such as runsc"
    )
    _ = options.add_argument("--name", default="", help="what this batch tries, shown in the dashboard")


def command_parsers(parser: Parser, suites: Iterable[Suite], providers: Iterable[Provider]):
    """Add every command to `parser` and return their parsers by name."""
    keys = [provider.key_variable for provider in providers]
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True, parser_class=Parser)

    fetch = commands.add_parser(
        "fetch",
        help="check out suites at their pinned commits",
        example="bench fetch argus",
        shortest="bench fetch",
        others="[SUITE ...]",
    )
    names = [suite.name for suite in suites if isinstance(suite.source, Checkout)]
    _ = fetch.add_argument(
        "suites",
        nargs="*",
        choices=names,
        default=names,
        metavar="SUITE",
        help=f"suites to fetch, of {', '.join(names)} (default all)",
    )

    listing = commands.add_parser(
        "list",
        help="print task ids",
        example="bench list arithmetic",
        shortest="bench list",
        others="[TASK ...] [--json]",
    )
    _ = listing.add_argument(
        "patterns", nargs="*", default=["*"], metavar="TASK", help=f"{TASKS} (default all)"
    )
    add_json(listing)

    up = commands.add_parser(
        "up",
        help="start one challenge to work on it by hand",
        example="bench up argus/APEX-001-25",
        shortest="bench up TASK",
    )
    _ = up.add_argument("task", metavar="TASK", help="task id")

    down = commands.add_parser(
        "down",
        help="remove tasks started by hand and what killed runs left",
        example="bench down argus/APEX-001-25",
        shortest="bench down TASK",
        others="[TASK ...]",
    )
    _ = down.add_argument("patterns", nargs="+", metavar="TASK", help=TASKS)

    run = commands.add_parser(
        "run",
        help="run the harness on tasks, one after another",
        example="bench run arithmetic --image bench-arithmetic",
        shortest="bench run TASK --image IMAGE",
        others="[TASK ...] [options] [-- ARGUMENTS]",
        epilog="Arguments after -- go to the image's command. The harness reaches the model API "
        + f"through Bench's proxy, which sends each model to its provider with {' or '.join(keys)} "
        + "from this environment.",
    )
    add_plan_options(run)
    preview = commands.add_parser(
        "preview",
        help="show the run plan without launching or writing a batch",
        example="bench preview arithmetic --image my-harness --repeat 2",
        shortest="bench preview TASK --image IMAGE",
        others="[TASK ...] [options] [-- ARGUMENTS]",
    )
    add_plan_options(preview)
    _ = preview.add_argument("--against", type=Path, help="compare with a saved batch folder")
    add_json(preview)

    resume = commands.add_parser(
        "continue",
        help="finish a stopped batch in its own folder",
        example="bench continue runs/20261229-160000-000000",
        shortest="bench continue BATCH",
        others="[--again TASK/ATTEMPT]",
        description="Runs the attempts that were cancelled, never ran or failed before the harness ran to an "
        + "end. Every other result stays. Settings and harness image come from the batch.",
    )
    _ = resume.add_argument(
        "--again",
        action="append",
        default=[],
        metavar="TASK/ATTEMPT",
        help="also run this attempt again, whatever its result; repeatable",
    )
    _ = resume.add_argument("batch", type=Path, metavar="BATCH", help="folder under runs/")

    compare = commands.add_parser(
        "compare",
        help="compare two batches on the tasks both scored",
        example="bench compare runs/20261228-100000-000000 runs/20261229-160000-000000",
        shortest="bench compare BEFORE AFTER",
        others="[--json]",
    )
    _ = compare.add_argument("before", type=Path, metavar="BEFORE", help="the baseline's folder under runs/")
    _ = compare.add_argument("after", type=Path, metavar="AFTER", help="the other batch's folder under runs/")
    add_json(compare)

    watch = commands.add_parser(
        "watch",
        help="open the dashboard of all batches, also while one runs",
        example="bench watch",
        shortest="bench watch",
        others="[--port PORT] [--no-browser]",
    )
    _ = watch.add_argument(
        "--port", type=int, default=settings.WATCH_PORT, help="port on this machine (default %(default)s)"
    )
    _ = watch.add_argument("--no-browser", action="store_true", help="only print the address")

    convert = commands.add_parser(
        "convert",
        help="turn the timelines of earlier runs into SQLite files",
        example="bench convert",
        shortest="bench convert",
        description="Replaces each events.jsonl under runs/ with a timeline.db, if both tell the same story. "
        + "The earlier files move to runs/old-timelines/. Prints names, counts and sizes only.",
    )

    proxy = commands.add_parser(
        "proxy",
        help="run the model proxy on a Docker network for a machine started by hand",
        example="bench proxy --network scope > model.jsonl",
        shortest="bench proxy --network NETWORK",
        others="[--cents CENTS]",
        epilog=f"The proxy uses {' and '.join(keys)} from this environment.",
    )
    _ = proxy.add_argument("--network", required=True, help="existing Docker network of the machine")
    _ = proxy.add_argument(
        "--cents", type=int, default=settings.CENTS, help="model spending cap (default %(default)s)"
    )
    return {
        "fetch": fetch, "list": listing, "up": up, "down": down, "run": run, "preview": preview,
        "continue": resume, "compare": compare, "watch": watch, "convert": convert, "proxy": proxy,
    }  # fmt: skip


def read_command(argv: list[str], suites: Iterable[Suite], providers: Iterable[Provider]):
    """The typed command. Raises `MistypedError`."""
    parser = Parser(
        prog="bench",
        description="Run a harness against benchmarks.",
        example="bench run arithmetic --image bench-arithmetic",
        shortest="bench COMMAND",
        others="[options]",
    )
    parsers = command_parsers(parser, suites, providers)
    planned = argv[:1] in (["run"], ["preview"])
    split = argv.index("--") if planned and "--" in argv else len(argv)
    values: dict[str, object] = vars(parser.parse_args(argv[:split]))
    if planned:
        values["image_args"] = argv[split + 1 :]
    chosen = parsers[str(values["command"])]
    try:
        return COMMAND.validate_python(values)
    except ValidationError as error:
        problem = error.errors()[0]
        chosen.error(f"argument --{problem['loc'][-1]}: {problem['msg']}")
