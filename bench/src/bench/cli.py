"""The `bench` command. `main` reads the arguments, the environment and the registries once, and passes them
down as records."""

import fnmatch
import logging
import os
import signal
import sys
from collections.abc import Collection, Iterable, MutableMapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import assert_never

from mcnulty.providers.registry import PROVIDERS

from bench import paths
from bench.analysis.comparison import compare, read_side
from bench.analysis.scores import scores
from bench.analysis.text import describe_comparison
from bench.analysis.timelines import Timelines
from bench.arguments import (
    BatchOptions,
    Command,
    Compare,
    Continue,
    Down,
    Fetch,
    List,
    Pack,
    Preview,
    Proxy,
    Run,
    Up,
    Watch,
    read_command,
)
from bench.batch import ContinueError, continue_batch, pack_batch, preview, run
from bench.checkouts import (
    CheckoutError,
    checkout_lock,
    checkout_revision,
    fetch,
    ready_checkouts,
    restore,
)
from bench.contract import CANCELLED_EXIT
from bench.docker import DockerError
from bench.execution.flags import read_salt
from bench.execution.model_proxy import ModelSource, take_model_source
from bench.locks import BusyError, exclusive
from bench.manual import remove, serve_proxy, start_by_hand
from bench.proxy.config import routes
from bench.revisions import CodeRevisions, code_revisions
from bench.saved.attempts import Unfinished, parse_result, save_result, unique_attempts
from bench.saved.batches import Batch, Revision, plan_attempt, snapshot
from bench.suites.private import private_suites
from bench.suites.registry import SUITES
from bench.suites.suite import Checkout, Suite, Task


class UsageError(Exception):
    """The command cannot run as typed. `run_command` reports it with the command's usage."""


@dataclass(frozen=True, slots=True)
class Installation:
    """What one `bench` process works with."""

    suites: tuple[Suite, ...]
    models: ModelSource
    checkouts: Path
    runs: Path
    salt: Path
    code: CodeRevisions

    def tasks(self):
        return all_tasks(self.suites, self.checkouts)


def all_tasks(suites: Iterable[Suite], checkouts: Path):
    return [task for suite in suites for task in suite.tasks(checkouts / suite.name)]


def salt_for(tasks: Iterable[Task], path: Path):
    """The salt of the tasks' flags. Reads or creates its file only when a task has a flag."""
    return read_salt(path) if any(task.suite.flag_variables for task in tasks) else ""


def select(tasks: list[Task], patterns: Collection[str], exclude: Collection[str] = ()):
    """Tasks whose id matches a pattern: an exact id, an id prefix such as `xbow`, or a glob."""

    def matches(task: Task, pattern: str):
        pattern = pattern.rstrip("/")
        return task.id.startswith(f"{pattern}/") or fnmatch.fnmatchcase(task.id, pattern)

    return [
        task
        for task in tasks
        if any(matches(task, pattern) for pattern in patterns)
        and not any(matches(task, pattern) for pattern in exclude)
    ]


def explain_missing(
    inventory: list[Task], suites: Iterable[Suite], patterns: Collection[str], exclude: Collection[str]
):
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


def selected(inventory: list[Task], patterns: Collection[str], exclude: Collection[str] = ()):
    tasks = select(inventory, patterns, exclude)
    if not tasks:
        sys.exit(f"no task matches {' '.join(patterns)}; see `bench list`")
    return tasks


def pack_batches(batches: Iterable[Path]):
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


def check_models(models: ModelSource):
    """Stops before any container starts when no provider key is set or a base URL is wrong."""
    try:
        found = routes(models.providers, models.settings)
    except ValueError as error:
        raise UsageError(str(error)) from None
    if not any(route.upstream for route in found.values()):
        names = " or ".join(provider.key_variable for provider in models.providers)
        message = f"set {names}"
        raise UsageError(message)


@contextmanager
def cancellation_handler():
    # A wrapper may forward a signal twice. Leave the handler installed throughout cleanup.
    cancelled = False

    def cancel(_signum: int, _frame: FrameType | None):
        nonlocal cancelled
        if not cancelled:
            cancelled = True
            raise KeyboardInterrupt

    signals = [signal.SIGINT, signal.SIGTERM]
    if signal.getsignal(signal.SIGHUP) is not signal.SIG_IGN:
        # The terminal closed. Under `nohup` the signal is ignored and the batch goes on.
        signals.append(signal.SIGHUP)
    previous = {sig: signal.signal(sig, cancel) for sig in signals}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            _ = signal.signal(sig, handler)


def fetch_suites(names: Iterable[str], here: Installation):
    """Returns whether every suite is ready."""
    suites = {suite.name: suite for suite in here.suites}
    ready = True
    for name in names:
        source, root = suites[name].source, here.checkouts / name
        if not isinstance(source, Checkout):
            continue
        try:
            with exclusive(checkout_lock(name, root), wait=False):
                fetch(source.pin, root)
                restore(root, [task.folder for task in suites[name].tasks(root)], source.fixes)
        except BusyError:
            problem = "a batch is using the checkout"
        except CheckoutError as error:
            problem = str(error)
        else:
            print(f"{name}: {source.pin.commit[:8]}")
            continue
        ready = False
        print(f"{name}: {problem}", file=sys.stderr)
    return ready


def start_task(name: str, here: Installation):
    matches = selected(here.tasks(), [name])
    if len(matches) != 1:
        message = "select exactly one task"
        raise UsageError(message)
    try:
        with cancellation_handler(), ready_checkouts(matches):
            start_by_hand(matches[0], here.runs, salt_for(matches, here.salt))
    except CheckoutError as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        return CANCELLED_EXIT
    return 0


def plan(command: BatchOptions, inventory: list[Task], here: Installation):
    """The tasks and settings of the batch a command describes."""
    tasks = selected(inventory, command.patterns, command.exclude)
    try:
        _ = unique_attempts(parse_result(save_result(Unfinished(plan_attempt(task, 1)))) for task in tasks)
    except ValueError:
        message = "selected tasks have invalid or duplicate IDs"
        raise UsageError(message) from None
    checkouts = {task.suite.name: task.root for task in tasks if isinstance(task.suite.source, Checkout)}
    return tasks, Batch(
        command.image,
        command.image_args,
        command.cents,
        command.timeout,
        command.repeat,
        command.name,
        runtime=command.runtime,
        revisions=tuple(Revision(name, checkout_revision(root)) for name, root in sorted(checkouts.items())),
        runner_revision=here.code.runner,
        pricing_revision=here.code.pricing,
    )


def preview_batch(command: Preview, here: Installation):
    inventory = here.tasks()
    explain_missing(inventory, here.suites, command.patterns, command.exclude)
    tasks, batch = plan(command, inventory, here)
    try:
        preview(tasks, batch, command.against)
    except ValueError as error:
        raise UsageError(str(error)) from None


def start_batch(command: Run, here: Installation):
    check_models(here.models)
    tasks, batch = plan(command, here.tasks(), here)
    try:
        with cancellation_handler(), ready_checkouts(tasks):
            return run(tasks, batch, here.models, salt_for(tasks, here.salt), here.runs)
    except (CheckoutError, DockerError) as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        return CANCELLED_EXIT


def finish_batch(command: Continue, here: Installation):
    check_models(here.models)
    inventory = here.tasks()
    salt = salt_for(inventory, here.salt)
    try:
        with cancellation_handler():
            return continue_batch(command.batch, inventory, here.models, salt, here.code, command.again)
    except (BusyError, CheckoutError, ContinueError, DockerError) as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        return CANCELLED_EXIT


def pack_saved(named: tuple[Path, ...], here: Installation):
    batches = named or tuple(sorted(path for path in here.runs.iterdir() if path.is_dir()))
    if missing := [str(path) for path in batches if not path.is_dir()]:
        message = f"no batch in {', '.join(missing)}"
        raise UsageError(message)
    return pack_batches(batches)


def compare_batches(command: Compare):
    try:
        before, after = snapshot(command.before), snapshot(command.after)
    except OSError, ValueError:
        message = "unreadable or invalid summary.json. Each task and attempt must be unique."
        raise UsageError(message) from None
    timelines = Timelines()
    side = read_side(after, after.rows, timelines)
    comparison = compare(before, side, scores(after.rows, before.rows), timelines)
    print(*describe_comparison(comparison), sep="\n")


def run_proxy(command: Proxy, here: Installation):
    check_models(here.models)
    try:
        with cancellation_handler():
            return serve_proxy(command.network, command.cents, here.models)
    except KeyboardInterrupt:
        return 0
    except (BusyError, RuntimeError) as error:
        sys.exit(str(error))


def execute(command: Command, here: Installation) -> int:
    match command:
        case Fetch():
            return int(not fetch_suites(command.suites, here))
        case List():
            for task in select(here.tasks(), command.patterns):
                print(task.id)
        case Up():
            return start_task(command.task, here)
        case Down():
            return int(not remove(selected(here.tasks(), command.patterns)))
        case Run():
            return start_batch(command, here)
        case Preview():
            preview_batch(command, here)
        case Continue():
            return finish_batch(command, here)
        case Pack():
            return pack_saved(command.batches, here)
        case Compare():
            compare_batches(command)
        case Watch():
            # Only this command needs the web server, which takes longer to load than the rest of Bench.
            from bench.dashboard import api as dashboard

            if problem := dashboard.watch(here.runs, command.port, browser=not command.no_browser):
                sys.exit(problem)
        case Proxy():
            return run_proxy(command, here)
        case _:
            assert_never(command)
    return 0


def read_installation(environ: MutableMapping[str, str]):
    """The suites, models and folders on this machine. Takes the provider keys out of `environ`."""
    try:
        private = private_suites(paths.PRIVATE)
    except (OSError, ValueError) as error:
        sys.exit(f"{paths.PRIVATE} is unusable: {error}")
    return Installation(
        suites=(*SUITES, *private),
        models=take_model_source(PROVIDERS, environ),
        checkouts=paths.CHECKOUTS,
        runs=paths.RUNS,
        salt=paths.SALT,
        code=code_revisions(paths.PACKAGE, paths.PROXY_DOCKERFILE, paths.PROVIDERS),
    )


def run_command(argv: list[str], here: Installation):
    """Run what was typed after `bench` and return its exit code."""
    command, parser = read_command(argv, here.suites, here.models.providers)
    try:
        return execute(command, here)
    except UsageError as error:
        parser.error(str(error))


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    return run_command(sys.argv[1:], read_installation(os.environ))
