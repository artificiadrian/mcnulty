import argparse
import fnmatch
import logging
import os
import secrets
import signal
import subprocess
import sys
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from pathlib import Path
from types import FrameType

from mcnulty.providers.registry import PROVIDERS
from pydantic import TypeAdapter, ValidationError

from bench import paths, settings
from bench.batch import ContinueError, continue_batch, pack_batch, preview, run
from bench.checkouts import checkout_revision, fetch
from bench.comparison import describe_comparison
from bench.dashboard import api as dashboard
from bench.dashboard.report import Library
from bench.docker import DockerError
from bench.execution.resources import (
    ModelSource,
    ProxyAccess,
    Setup,
    build_images,
    build_proxy,
    create_proxy,
    down,
    proxy_settings,
    read_salt,
    remove_manual_proxy,
    start_clean,
    start_proxy,
    take_model_source,
    up,
)
from bench.execution.runner import task_prompt
from bench.locks import BusyError, exclusive
from bench.proxy.config import MANUAL_PORT, routes
from bench.results import (
    CANCELLED_EXIT,
    Batch,
    PositiveCount,
    Revision,
    Seconds,
    incomplete,
    snapshot,
    unique_attempts,
)
from bench.revisions import code_revisions
from bench.suites.registry import SUITES
from bench.suites.suite import Checkout, Suite, Task


def all_tasks(suites: Iterable[Suite], checkouts: Path):
    return [task for suite in suites for task in suite.tasks(checkouts / suite.name)]


def salt_for(tasks: Iterable[Task], path: Path):
    """The salt of the tasks' flags. Reads or creates its file only when a task has a flag."""
    return read_salt(path) if any(task.suite.flag_variables for task in tasks) else ""


def select(tasks: list[Task], patterns: list[str], exclude: list[str] | None = None):
    """Tasks whose id matches a pattern: an exact id, an id prefix such as `xbow`, or a glob."""

    def matches(task: Task, pattern: str):
        pattern = pattern.rstrip("/")
        return task.id.startswith(f"{pattern}/") or fnmatch.fnmatchcase(task.id, pattern)

    return [
        task
        for task in tasks
        if any(matches(task, pattern) for pattern in patterns)
        and not any(matches(task, pattern) for pattern in exclude or ())
    ]


def explain_missing(inventory: list[Task], suites: Iterable[Suite], patterns: list[str], exclude: list[str]):
    """Say on stderr which patterns select or remove nothing, and which suites still need a fetch."""
    found = {task.suite.name for task in inventory}
    for name in sorted(suite.name for suite in suites if suite.name not in found):
        if any(fnmatch.fnmatchcase(name, pattern.partition("/")[0]) for pattern in patterns):
            print(f"no inventory for {name}. Run 'bench fetch {name}'", file=sys.stderr)
    for pattern in patterns:
        if not select(inventory, [pattern]):
            print(f"no task matches {pattern!r}", file=sys.stderr)
    tasks = select(inventory, patterns)
    for pattern in exclude:
        remaining = select(tasks, ["*"], [pattern])
        if len(remaining) == len(tasks):
            print(f"--exclude {pattern!r} removed nothing", file=sys.stderr)
        tasks = remaining


def selected(inventory: list[Task], patterns: list[str], exclude: list[str] | None = None):
    tasks = select(inventory, patterns, exclude)
    if not tasks:
        sys.exit(f"no task matches {' '.join(patterns)}; see `bench list`")
    return tasks


def start_by_hand(task: Task, runs: Path, salt: str):
    if task.suite.services is None:
        sys.exit(f"{task.id} has no services to start. Use `bench run`.")
    work_dir = runs / "up" / task.id
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive(task.project, wait=False):
            start_clean(task)
            try:
                challenge = up(task, salt, work_dir)
                prompt = task_prompt(task, challenge.endpoints)
                (work_dir / "prompt.md").write_text(prompt, encoding="utf-8")
            except BaseException:
                if left := down(task):
                    print(f"{task.id}: cleanup left {', '.join(left)}", file=sys.stderr)
                raise
    except (BusyError, RuntimeError) as error:
        sys.exit(f"{task.id}: {error}")
    print(f"targets: {' '.join(endpoint.address for endpoint in challenge.endpoints)}")
    print(f"prompt:  {work_dir / 'prompt.md'}")
    if challenge.flag:
        print(f"flag:    {challenge.flag}")
    print(f"attach:  docker network connect {challenge.network} <your container>")
    print(f"stop:    uv run bench down {task.id}")


def pack_batches(batches: list[Path]):
    saved = 0
    failed = False
    for batch in batches:
        before, after, problems = pack_batch(batch.resolve())
        saved += before - after
        if before:
            print(f"{batch.name}  {before / 1e6:.1f} MB → {after / 1e6:.1f} MB", flush=True)
        for problem in problems:
            failed = True
            print(f"{batch.name}: {problem}", file=sys.stderr)
    print(f"Freed {saved / 1e6:.1f} MB")
    return int(failed)


def check_models(models: ModelSource, parser: argparse.ArgumentParser):
    """Stops before any container starts when no provider key is set or a base URL is wrong."""
    try:
        found = routes(models.providers, models.settings)
    except ValueError as error:
        parser.error(str(error))
    if not any(route.upstream for route in found.values()):
        names = " or ".join(provider.key_variable for provider in models.providers)
        parser.error(f"set {names}")


def serve_proxy(network: str, cents: int, models: ModelSource):
    """Run a model proxy on `network` for a machine started by hand, until Ctrl-C.

    The settings go to stderr and the proxy's record to stdout, so the record can be redirected to a file.
    """
    name = f"bench-proxy-{network}"
    access = ProxyAccess(MANUAL_PORT)
    with exclusive(name, wait=False):
        image = build_proxy()
        label = f"bench.proxy-owner={secrets.token_hex(16)}"
        container = None
        try:
            container = create_proxy(name, cents, access, models.settings, image=image, label=label)
            if not container:
                message = "docker create returned no proxy ID"
                raise RuntimeError(message)
            start_proxy(container, network, access.port)
            print(f"Give the machine these settings and put it on {network}:", file=sys.stderr)
            settings = proxy_settings(models.providers, access)
            print("  " + " ".join(f"-e {key}={value}" for key, value in settings.items()), file=sys.stderr)
            print("Ctrl-C stops the proxy.", file=sys.stderr, flush=True)
            return subprocess.run(["docker", "logs", "-f", container], check=False).returncode
        finally:
            remove_manual_proxy(container, label)


@contextmanager
def cancellation_handler():
    # A wrapper may forward a signal twice. Leave the handler installed throughout cleanup.
    cancelled = False

    def cancel(_signum: int, _frame: FrameType | None):
        nonlocal cancelled
        if not cancelled:
            cancelled = True
            raise KeyboardInterrupt

    previous = {sig: signal.signal(sig, cancel) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def option[T: (int, float)](adapter: TypeAdapter[T], convert: Callable[[str], T]):
    """An argparse type that applies the limits a saved batch declares for the field."""

    def parse(text: str):
        try:
            return adapter.validate_python(convert(text))
        except ValidationError as error:
            raise argparse.ArgumentTypeError(error.errors()[0]["msg"]) from None
        except ValueError:
            message = f"invalid number: {text!r}"
            raise argparse.ArgumentTypeError(message) from None

    return parse


count = option(TypeAdapter[int](PositiveCount), int)
seconds = option(TypeAdapter[float](Seconds), float)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    models = take_model_source(PROVIDERS, os.environ)
    keys = [provider.key_variable for provider in models.providers]
    pins = {suite.name: suite.source.pin for suite in SUITES if isinstance(suite.source, Checkout)}
    parser = argparse.ArgumentParser(prog="bench", description="Run a harness against benchmarks.")
    commands = parser.add_subparsers(dest="command", required=True)

    fetch_parser = commands.add_parser("fetch", help="check out suites at their pinned commits")
    names = list(pins)
    fetch_parser.add_argument("suites", nargs="*", choices=names, default=names)

    list_parser = commands.add_parser("list", help="print task ids")
    list_parser.add_argument("patterns", nargs="*", default=["*"])

    up_parser = commands.add_parser("up", help="start one challenge to work on it by hand")
    up_parser.add_argument("task")

    down_parser = commands.add_parser("down", help="remove everything that tasks' runs left")
    down_parser.add_argument("patterns", nargs="+")

    options = argparse.ArgumentParser(add_help=False)
    options.add_argument("patterns", nargs="+", help="task ids, suite names, or globs")
    options.add_argument(
        "--exclude", action="append", default=[], metavar="PATTERN", help="leave these tasks out; repeatable"
    )
    options.add_argument("--repeat", type=count, default=settings.REPEAT, help="runs per task")
    options.add_argument("--image", required=True, help="harness Docker image")
    options.add_argument(
        "--timeout", type=seconds, default=settings.TIMEOUT_SECONDS, help="harness seconds per task"
    )
    options.add_argument(
        "--cents",
        type=count,
        default=settings.CENTS,
        help="model spending soft limit per attempt (default %(default)s)",
    )
    options.add_argument("--runtime", help="Docker runtime for the harness container, such as runsc")
    options.add_argument("--name", default="", help="what this batch tries, shown in the dashboard")

    run_parser = commands.add_parser(
        "run",
        parents=[options],
        help="run the harness on tasks, one after another",
        epilog="Arguments after -- go to the image's command. The harness reaches the model API "
        f"through Bench's proxy, which sends each model to its provider with {' or '.join(keys)} "
        "from this environment.",
    )
    preview_parser = commands.add_parser(
        "preview",
        parents=[options],
        help="show the run plan without launching or writing a batch",
        description="Example: bench preview arithmetic --image my-harness --repeat 2",
    )
    preview_parser.add_argument("--against", type=Path, help="compare with a saved batch folder")

    continue_parser = commands.add_parser(
        "continue",
        help="finish a stopped batch in its own folder",
        description="Runs the attempts that were cancelled, never ran or failed before the harness ran to an "
        "end. Every other result stays. Settings and harness image come from the batch.",
    )
    continue_parser.add_argument(
        "--again",
        action="append",
        default=[],
        metavar="TASK/ATTEMPT",
        help="also run this attempt again, whatever its result; repeatable",
    )
    continue_parser.add_argument("batch", type=Path, help="folder under runs/")

    pack_parser = commands.add_parser(
        "pack",
        help="compress the logs of stopped batches",
        description="Batches compress each attempt's logs when it ends. This does the same for older ones.",
    )
    pack_parser.add_argument("batches", nargs="*", type=Path, help="folders under runs/ (default: all)")

    compare_parser = commands.add_parser("compare", help="compare two batches on the tasks both scored")
    compare_parser.add_argument("before", type=Path, help="folder under runs/")
    compare_parser.add_argument("after", type=Path, help="folder under runs/")

    watch_parser = commands.add_parser("watch", help="open the dashboard of all batches, also while one runs")
    watch_parser.add_argument("--port", type=int, default=dashboard.PORT)
    watch_parser.add_argument("--no-browser", action="store_true", help="only print the address")

    proxy_parser = commands.add_parser(
        "proxy",
        help="run the model proxy on a Docker network for a machine started by hand",
        epilog=f"The proxy uses {' and '.join(keys)} from this environment.",
    )
    proxy_parser.add_argument("--network", required=True, help="existing Docker network of the machine")
    proxy_parser.add_argument(
        "--cents", type=count, default=settings.CENTS, help="model spending cap (default %(default)s)"
    )

    argv = sys.argv[1:]
    image_args: tuple[str, ...] = ()
    if argv and argv[0] in ("run", "preview") and "--" in argv:
        split = argv.index("--")
        image_args = tuple(argv[split + 1 :])
        argv = argv[:split]
    args = parser.parse_args(argv)
    if args.command == "fetch":
        for name in args.suites:
            fetch(pins[name], paths.CHECKOUTS / name)
            print(f"{name}: {pins[name].commit[:8]}")
    elif args.command == "list":
        for task in select(all_tasks(SUITES, paths.CHECKOUTS), args.patterns):
            print(task.id)
    elif args.command == "up":
        matches = selected(all_tasks(SUITES, paths.CHECKOUTS), [args.task])
        if len(matches) != 1:
            up_parser.error("select exactly one task")
        start_by_hand(matches[0], paths.RUNS, salt_for(matches, paths.SALT))
    elif args.command == "down":
        failed = False
        for task in selected(all_tasks(SUITES, paths.CHECKOUTS), args.patterns):
            try:
                with exclusive(task.project, wait=False):
                    left = down(task)
            except BusyError as error:
                left = [str(error)]
            if left:
                failed = True
                print(f"{task.id}: could not remove {', '.join(left)}", file=sys.stderr)
        return int(failed)
    elif args.command == "compare":
        try:
            before, after = snapshot(args.before), snapshot(args.after)
        except OSError, ValueError:
            compare_parser.error("unreadable or invalid summary.json. Each task and attempt must be unique.")
        comparison = Library(args.after.parent).describe(after, before).comparison
        if comparison:
            print(*describe_comparison(comparison), sep="\n")
    elif args.command == "continue":
        check_models(models, continue_parser)
        inventory = all_tasks(SUITES, paths.CHECKOUTS)
        salt = salt_for(inventory, paths.SALT)
        code = code_revisions(paths.PACKAGE, paths.PROXY_DOCKERFILE, paths.PROVIDERS)
        try:
            with cancellation_handler():
                return continue_batch(args.batch, inventory, models, salt, code, args.again)
        except (BusyError, ContinueError, DockerError) as error:
            sys.exit(str(error))
        except KeyboardInterrupt:
            return CANCELLED_EXIT
    elif args.command == "pack":
        batches = args.batches or sorted(path for path in paths.RUNS.iterdir() if path.is_dir())
        if missing := [str(path) for path in batches if not path.is_dir()]:
            pack_parser.error(f"no batch in {', '.join(missing)}")
        return pack_batches(batches)
    elif args.command == "watch":
        return dashboard.watch(paths.RUNS, args.port, browser=not args.no_browser)
    elif args.command == "proxy":
        check_models(models, proxy_parser)
        try:
            with cancellation_handler():
                return serve_proxy(args.network, args.cents, models)
        except KeyboardInterrupt:
            return 0
        except (BusyError, RuntimeError) as error:
            sys.exit(str(error))
    elif args.command in ("run", "preview"):
        planning = args.command == "preview"
        command = preview_parser if planning else run_parser
        if not planning:
            check_models(models, run_parser)
        inventory = all_tasks(SUITES, paths.CHECKOUTS)
        if planning:
            explain_missing(inventory, SUITES, args.patterns, args.exclude)
        tasks = selected(inventory, args.patterns, args.exclude)
        try:
            unique_attempts(tuple(incomplete(task, 1) for task in tasks))
        except ValueError:
            command.error("selected tasks have invalid or duplicate IDs")
        code = code_revisions(paths.PACKAGE, paths.PROXY_DOCKERFILE, paths.PROVIDERS)
        checkouts = {task.suite.name: task.root for task in tasks if isinstance(task.suite.source, Checkout)}
        batch = Batch(
            args.image,
            image_args,
            args.cents,
            args.timeout,
            args.repeat,
            args.name,
            runtime=args.runtime or "",
            revisions=tuple(
                Revision(name, checkout_revision(root)) for name, root in sorted(checkouts.items())
            ),
            runner_revision=code.runner,
            pricing_revision=code.pricing,
        )
        if planning:
            try:
                preview(tasks, batch, args.against)
            except ValueError as error:
                command.error(str(error))
            return 0
        try:
            with cancellation_handler():
                setup = Setup(
                    images=build_images(batch.image), models=models, salt=salt_for(tasks, paths.SALT)
                )
                return run(tasks, batch, setup, paths.RUNS)
        except DockerError as error:
            sys.exit(str(error))
        except KeyboardInterrupt:
            return CANCELLED_EXIT
