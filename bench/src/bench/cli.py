"""The `bench` command. `main` reads the arguments, the environment and the registries once, and passes them
down as records."""

import fnmatch
import logging
import os
import signal
import sys
from collections import Counter
from collections.abc import Collection, Iterable, MutableMapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import assert_never

from mcnulty.providers.registry import PROVIDERS

from bench import paths
from bench.analysis.comparison import compare, describe_side, paired_rows
from bench.analysis.scores import scores
from bench.analysis.text import describe_comparison
from bench.analysis.timelines import Timelines
from bench.arguments import (
    BatchOptions,
    Command,
    Compare,
    Continue,
    Convert,
    Down,
    Fetch,
    List,
    Preview,
    Proxy,
    Run,
    Up,
    Watch,
    read_command,
)
from bench.batch import ContinueError, continue_batch, preview, run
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
from bench.execution.compose import IsolationError
from bench.execution.model_proxy import ModelSource, take_model_source
from bench.locks import BusyError, exclusive
from bench.manual import remove, serve_proxy, start_by_hand
from bench.proxy.config import routes
from bench.revisions import Code, read_code
from bench.saved.attempts import Unfinished, cause, listed, save_result
from bench.saved.batches import Batch, Revision, plan_attempt, snapshot
from bench.suites.files import FilesError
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
    code: Code

    def tasks(self):
        return [task for suite in self.suites for task in suite.tasks(self.checkouts / suite.name)]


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


def explain_unfetched(inventory: list[Task], suites: Iterable[Suite], patterns: Collection[str]):
    """Say on stderr which of the suites that the patterns name still need a fetch. Returns all that do."""
    found = {task.suite.name for task in inventory}
    unfetched = sorted(suite.name for suite in suites if suite.name not in found)
    for name in unfetched:
        if any(fnmatch.fnmatchcase(name, pattern.partition("/")[0]) for pattern in patterns):
            print(f"no inventory for {name}. Run 'bench fetch {name}'", file=sys.stderr)
    return unfetched


def explain_missing(
    inventory: list[Task], suites: Iterable[Suite], patterns: Collection[str], exclude: Collection[str]
):
    """Say on stderr which patterns select or remove nothing, and which suites still need a fetch."""
    _ = explain_unfetched(inventory, suites, patterns)
    for pattern in patterns:
        if not select(inventory, [pattern]):
            print(f"no task matches {pattern!r}", file=sys.stderr)
    tasks = select(inventory, patterns)
    for pattern in exclude:
        remaining = select(tasks, ["*"], [pattern])
        if len(remaining) == len(tasks):
            print(f"--exclude {pattern!r} removed nothing", file=sys.stderr)
        tasks = remaining


def check_patterns(
    inventory: list[Task], suites: Iterable[Suite], patterns: Collection[str], exclude: Collection[str]
):
    """Stops a batch with a mistyped pattern, because it would leave tasks out or pay for excluded ones."""
    unfetched = explain_unfetched(inventory, suites, patterns)
    wrong = [repr(pattern) for pattern in patterns if not select(inventory, [pattern])]
    # Excluding a suite without a checkout changes nothing.
    wrong += [
        f"--exclude {pattern!r}"
        for pattern in exclude
        if not select(inventory, [pattern]) and pattern.partition("/")[0] not in unfetched
    ]
    if wrong:
        message = f"nothing started, because no task matches {listed(wrong)}; see `bench list`"
        raise UsageError(message)


def selected(inventory: list[Task], patterns: Collection[str], exclude: Collection[str] = ()):
    tasks = select(inventory, patterns, exclude)
    if not tasks:
        sys.exit(f"no task matches {' '.join(patterns)}; see `bench list`")
    return tasks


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
        message = f"select exactly one task, not {len(matches)}: {listed([task.id for task in matches])}"
        raise UsageError(message)
    with cancellation_handler(), ready_checkouts(matches):
        start_by_hand(matches[0], here.runs)
    return 0


def check_ids(tasks: list[Task]):
    """Stops a batch whose results could not be saved."""

    def savable(task: Task):
        try:
            return bool(save_result(Unfinished(plan_attempt(task, 1))))
        except ValueError:
            return False

    invalid = [repr(task.id) for task in tasks if not savable(task)]
    repeated = [repr(name) for name, times in Counter(task.id for task in tasks).items() if times > 1]
    found = (("invalid", invalid), ("duplicate", repeated))
    if problems := [f"{kind} IDs: {listed(names)}" for kind, names in found if names]:
        message = f"selected tasks have {'; '.join(problems)}"
        raise UsageError(message)


def plan(command: BatchOptions, inventory: list[Task], here: Installation):
    """The tasks and settings of the batch a command describes."""
    tasks = selected(inventory, command.patterns, command.exclude)
    check_ids(tasks)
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
        versions=(here.code.version,),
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
    inventory = here.tasks()
    check_patterns(inventory, here.suites, command.patterns, command.exclude)
    tasks, batch = plan(command, inventory, here)
    with cancellation_handler(), ready_checkouts(tasks):
        return run(tasks, batch, here.models, here.runs, here.code)


def finish_batch(command: Continue, here: Installation):
    check_models(here.models)
    inventory = here.tasks()
    with cancellation_handler():
        return continue_batch(command.batch, inventory, here.models, here.code, command.again)


def open_batch(folder: Path):
    try:
        return snapshot(folder)
    except OSError as error:
        message = f"no readable summary.json in {folder}: {cause(error)}"
    except ValueError as error:
        message = f"invalid summary.json in {folder}: {cause(error)}"
    raise UsageError(message)


def compare_batches(command: Compare):
    before, after = open_batch(command.before), open_batch(command.after)
    timelines = Timelines()
    old, new = (
        describe_side(batch, tuple((row, timelines.summary(batch, row)) for row in rows))
        for batch, rows in ((before, paired_rows(before, after)), (after, after.rows))
    )
    comparison = compare(old, new, scores(after.rows, before.rows))
    print(*describe_comparison(comparison), sep="\n")


def run_proxy(command: Proxy, here: Installation):
    check_models(here.models)
    try:
        with cancellation_handler():
            return serve_proxy(command.network, command.cents, here.models)
    except KeyboardInterrupt:
        # Its normal end.
        return 0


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
        case Compare():
            compare_batches(command)
        case Watch():
            # Only this command needs the web server, which takes longer to load than the rest of Bench.
            from bench.dashboard import api as dashboard

            if problem := dashboard.watch(here.runs, command.port, browser=not command.no_browser):
                sys.exit(problem)
        case Convert():
            # Only this command knows the earlier format.
            from bench.conversion.convert import convert

            return int(not convert(here.runs))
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
    try:
        code = read_code(paths.REPOSITORY, paths.PACKAGE, paths.PROXY_DOCKERFILE, paths.PROVIDERS, PROVIDERS)
    except (OSError, CheckoutError) as error:
        sys.exit(f"Bench cannot read its own code: {error}")
    return Installation(
        suites=(*SUITES, *private),
        models=take_model_source(PROVIDERS, environ),
        checkouts=paths.CHECKOUTS,
        runs=paths.RUNS,
        code=code,
    )


def run_command(argv: list[str], here: Installation):
    """Run what was typed after `bench` and return its exit code."""
    command, parser = read_command(argv, here.suites, here.models.providers)
    try:
        return execute(command, here)
    except UsageError as error:
        parser.error(str(error))
    except (BusyError, CheckoutError, ContinueError, DockerError, FilesError, IsolationError) as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        return CANCELLED_EXIT


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    return run_command(sys.argv[1:], read_installation(os.environ))
