"""What can be typed after `bench`: one record per command, beside the flags that fill it."""

import argparse
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Literal

from mcnulty.providers.base import Provider
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from bench import settings
from bench.saved.attempts import PositiveCount
from bench.saved.batches import Seconds
from bench.suites.suite import Checkout, Suite


class Record(BaseModel, frozen=True, extra="forbid"):
    pass


class Fetch(Record, frozen=True):
    command: Literal["fetch"]
    suites: tuple[str, ...]


class List(Record, frozen=True):
    command: Literal["list"]
    patterns: tuple[str, ...]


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


class Continue(Record, frozen=True):
    command: Literal["continue"]
    batch: Path
    again: tuple[str, ...]


class Compare(Record, frozen=True):
    command: Literal["compare"]
    before: Path
    after: Path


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


def plan_options():
    options = argparse.ArgumentParser(add_help=False)
    _ = options.add_argument("patterns", nargs="+", help="task ids, suite names, or globs")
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
    return options


def command_parsers(parser: argparse.ArgumentParser, suites: Iterable[Suite], providers: Iterable[Provider]):
    """Add every command to `parser` and return their parsers by name."""
    keys = [provider.key_variable for provider in providers]
    commands = parser.add_subparsers(dest="command", required=True)

    fetch = commands.add_parser("fetch", help="check out suites at their pinned commits")
    names = [suite.name for suite in suites if isinstance(suite.source, Checkout)]
    _ = fetch.add_argument(
        "suites", nargs="*", choices=names, default=names, help="suites to fetch (default all)"
    )

    listing = commands.add_parser("list", help="print task ids")
    _ = listing.add_argument(
        "patterns", nargs="*", default=["*"], help="task ids, suite names, or globs (default all)"
    )

    up = commands.add_parser("up", help="start one challenge to work on it by hand")
    _ = up.add_argument("task", help="task id")

    down = commands.add_parser("down", help="remove tasks started by hand and what killed runs left")
    _ = down.add_argument("patterns", nargs="+", help="task ids, suite names, or globs")

    options = plan_options()
    run = commands.add_parser(
        "run",
        parents=[options],
        help="run the harness on tasks, one after another",
        epilog="Arguments after -- go to the image's command. The harness reaches the model API "
        + f"through Bench's proxy, which sends each model to its provider with {' or '.join(keys)} "
        + "from this environment.",
    )
    preview = commands.add_parser(
        "preview",
        parents=[options],
        help="show the run plan without launching or writing a batch",
        description="Example: bench preview arithmetic --image my-harness --repeat 2",
    )
    _ = preview.add_argument("--against", type=Path, help="compare with a saved batch folder")

    resume = commands.add_parser(
        "continue",
        help="finish a stopped batch in its own folder",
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
    _ = resume.add_argument("batch", type=Path, help="folder under runs/")

    compare = commands.add_parser("compare", help="compare two batches on the tasks both scored")
    _ = compare.add_argument("before", type=Path, help="folder under runs/")
    _ = compare.add_argument("after", type=Path, help="folder under runs/")

    watch = commands.add_parser("watch", help="open the dashboard of all batches, also while one runs")
    _ = watch.add_argument(
        "--port", type=int, default=settings.WATCH_PORT, help="port on this machine (default %(default)s)"
    )
    _ = watch.add_argument("--no-browser", action="store_true", help="only print the address")

    convert = commands.add_parser(
        "convert",
        help="turn the timelines of earlier runs into SQLite files",
        description="Replaces each events.jsonl under runs/ with a timeline.db, if both tell the same story. "
        + "The earlier files move to runs/old-timelines/. Prints names, counts and sizes only.",
    )

    proxy = commands.add_parser(
        "proxy",
        help="run the model proxy on a Docker network for a machine started by hand",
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
    """The typed command and its parser, which reports what is found wrong with the command later."""
    parser = argparse.ArgumentParser(prog="bench", description="Run a harness against benchmarks.")
    parsers = command_parsers(parser, suites, providers)
    planned = argv[:1] in (["run"], ["preview"])
    split = argv.index("--") if planned and "--" in argv else len(argv)
    values: dict[str, object] = vars(parser.parse_args(argv[:split]))
    if planned:
        values["image_args"] = argv[split + 1 :]
    chosen = parsers[str(values["command"])]
    try:
        return COMMAND.validate_python(values), chosen
    except ValidationError as error:
        problem = error.errors()[0]
        chosen.error(f"argument --{problem['loc'][-1]}: {problem['msg']}")
