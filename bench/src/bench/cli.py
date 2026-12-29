"""The `bench` command. `main` reads the arguments, the environment and the registries once, and passes them
down as records."""

import fnmatch
import logging
import os
import signal
import sys
from collections import Counter
from collections.abc import Collection, Iterable, MutableMapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import assert_never

from mcnulty.providers.registry import PROVIDERS
from pydantic import BaseModel

from bench import paths
from bench.analysis.comparison import Comparison, compare, describe_side, paired_rows
from bench.analysis.scores import scores
from bench.analysis.text import counted, describe_change, describe_comparison, describe_tasks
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
from bench.batch import ContinueError, continue_batch, describe_plan, order_heading, preview, run
from bench.checkouts import (
    CheckoutError,
    checkout_lock,
    checkout_revision,
    fetch,
    ready_checkouts,
    restore,
)
from bench.contract import CANCELLED_EXIT, TASK_FOLDER
from bench.docker import DockerError
from bench.execution.compose import IsolationError
from bench.execution.model_proxy import ModelSource, take_model_source
from bench.locks import BusyError, exclusive
from bench.manual import remove, serve_proxy, start_by_hand
from bench.proxy.config import routes
from bench.records import Record
from bench.revisions import Code, read_code
from bench.saved.attempts import Unfinished, cause, listed, save_result
from bench.saved.batches import Batch, Revision, plan_attempt, snapshot
from bench.suites.files import FilesError
from bench.suites.private import private_suites
from bench.suites.registry import SUITES
from bench.suites.suite import Checkout, Suite, Task
from bench.terminal.output import RUNNER, Console, Mark, Output, Relay, Style, read_console
from bench.terminal.parser import MistypedError, suggestion
from bench.terminal.progress import Working, displayed


class UsageError(Exception):
    """The command cannot run as typed. `run_command` reports it and exits with 2."""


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


@dataclass(frozen=True, slots=True)
class Found:
    """What the typed patterns select."""

    tasks: tuple[Task, ...]
    not_downloaded: tuple[str, ...]
    """The suites that the patterns name and that still need a fetch."""
    unmatched: tuple[str, ...]
    """The patterns that select nothing, except those that only name such a suite."""


def unfetched(inventory: Iterable[Task], suites: Iterable[Suite]):
    found = {task.suite.name for task in inventory}
    return sorted(suite.name for suite in suites if suite.name not in found)


def names_suite(pattern: str, suite: str):
    return fnmatch.fnmatchcase(suite, pattern.partition("/")[0])


def find(inventory: list[Task], suites: Iterable[Suite], patterns: Collection[str]):
    missing = [
        name
        for name in unfetched(inventory, suites)
        if any(names_suite(pattern, name) for pattern in patterns)
    ]
    return Found(
        tasks=tuple(select(inventory, patterns)),
        not_downloaded=tuple(missing),
        unmatched=tuple(
            pattern
            for pattern in patterns
            if not select(inventory, [pattern]) and not any(names_suite(pattern, name) for name in missing)
        ),
    )


def fetch_hint(names: Sequence[str]):
    verb = "is" if len(names) == 1 else "are"
    return f"{', '.join(names)} {verb} not downloaded. Run: {RUNNER} bench fetch {' '.join(names)}"


def no_match(
    unmatched: Collection[str],
    inventory: Iterable[Task],
    suites: Iterable[Suite],
    exclusions: Iterable[str] = (),
):
    """Says that patterns and `exclusions` match nothing, and what may have been meant."""
    ids, names = [task.id for task in inventory], [suite.name for suite in suites]
    wrong = ", ".join((*map(repr, unmatched), *exclusions))
    meant = [suggestion(pattern, ids if "/" in pattern else names) for pattern in unmatched]
    hint = next(filter(None, meant), f"See: {RUNNER} bench list")
    return f"no task matches {wrong}. {hint}"


def explain(found: Found, inventory: list[Task], here: Installation, err: Output):
    """Say once what is missing."""
    if found.not_downloaded:
        err.line(fetch_hint(found.not_downloaded), style=Style.YELLOW)
    if found.unmatched:
        err.line(no_match(found.unmatched, inventory, here.suites), style=Style.YELLOW)


def explain_exclusions(tasks: Iterable[Task], exclude: Iterable[str], err: Output):
    remaining = list(tasks)
    for pattern in exclude:
        left = select(remaining, ["*"], [pattern])
        if len(left) == len(remaining):
            err.line(f"--exclude {pattern!r} removed nothing", style=Style.YELLOW)
        remaining = left


def check_patterns(
    inventory: list[Task], suites: Iterable[Suite], patterns: Collection[str], exclude: Collection[str]
):
    """Stops a batch with a mistyped pattern, because it would leave tasks out or pay for excluded ones.
    Returns what to tell the user about suites that a pattern such as `*` leaves out."""
    suites = tuple(suites)
    found = find(inventory, suites, patterns)
    missing = unfetched(inventory, suites)
    # Excluding a suite without a checkout changes nothing.
    wrong = [
        f"--exclude {pattern!r}"
        for pattern in exclude
        if not select(inventory, [pattern]) and pattern.partition("/")[0] not in missing
    ]
    hint = fetch_hint(found.not_downloaded) if found.not_downloaded else ""
    if found.unmatched or wrong:
        problem = f"nothing started: {no_match(found.unmatched, inventory, suites, wrong)}"
        raise UsageError("\n".join(filter(None, (hint, problem))))
    if not all(select(inventory, [pattern]) for pattern in patterns):
        raise UsageError(hint)
    return hint


def selected(inventory: list[Task], patterns: Collection[str], exclude: Collection[str] = ()):
    tasks = select(inventory, patterns, exclude)
    if not tasks:
        without = f" without {', '.join(exclude)}" if exclude else ""
        sys.exit(f"no task matches {' '.join(patterns)}{without}. See: {RUNNER} bench list")
    return tasks


def named_tasks(patterns: Collection[str], here: Installation):
    """The tasks that a command works on. Stops with the reason when there are none."""
    inventory = here.tasks()
    found = find(inventory, here.suites, patterns)
    if found.unmatched:
        sys.exit(no_match(found.unmatched, inventory, here.suites))
    if not found.tasks:
        sys.exit(fetch_hint(found.not_downloaded))
    return list(found.tasks)


class Inventory(Record):
    """The tasks that `bench list` finds, as `--json` prints them."""

    tasks: tuple[str, ...]
    not_downloaded: tuple[str, ...]
    unmatched: tuple[str, ...]


def print_json(document: BaseModel, out: Output):
    # Escaped, because control codes above ASCII would reach the terminal.
    out.write(document.model_dump_json(indent=2, ensure_ascii=True) + "\n")


def list_tasks(command: List, here: Installation, console: Console):
    inventory, out = here.tasks(), console.out
    found = find(inventory, here.suites, command.patterns)
    ids = tuple(task.id for task in found.tasks)
    if command.as_json:
        document = Inventory(tasks=ids, not_downloaded=found.not_downloaded, unmatched=found.unmatched)
        print_json(document, out)
    elif out.terminal:
        out.lines(describe_tasks(ids), heading=Style.BOLD)
    else:
        out.lines(ids)
    explain(found, inventory, here, console.err)
    return int(not all(select(inventory, [pattern]) for pattern in command.patterns))


def check_models(models: ModelSource):
    """Stops before any container starts when no provider key is set or a base URL is wrong."""
    try:
        found = routes(models.providers, models.settings)
    except ValueError as error:
        raise UsageError(str(error)) from None
    if not any(route.upstream for route in found.values()):
        names = " or ".join(provider.key_variable for provider in models.providers)
        message = f"no model API key: set {names}"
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


READY = Mark("✓", "ready", Style.GREEN)
STOPPED = Mark("✗", "failed", Style.RED)


def fetch_suites(names: Iterable[str], here: Installation, console: Console):
    """Returns whether every suite is ready."""
    suites = {suite.name: suite for suite in here.suites}
    ready = True
    for name in names:
        source, root = suites[name].source, here.checkouts / name
        if not isinstance(source, Checkout):
            continue
        try:
            with displayed(console) as show, exclusive(checkout_lock(name, root), wait=False):
                show(Working("fetching", name))
                fetch(source.pin, root)
                restore(root, [task.folder for task in suites[name].tasks(root)], source.fixes)
        except BusyError:
            problem = "a batch is using the checkout. Try again when it ends"
        except CheckoutError as error:
            problem = str(error)
        else:
            console.out.row(READY, name, source.pin.commit[:8])
            continue
        ready = False
        console.err.row(STOPPED, name, note=problem)
    return ready


def start_task(name: str, here: Installation, console: Console):
    matches = named_tasks([name], here)
    if len(matches) != 1:
        message = f"select exactly one task, not {len(matches)}: {listed([task.id for task in matches])}"
        raise UsageError(message)
    [task] = matches
    with displayed(console) as show, cancellation_handler(), ready_checkouts(matches):
        show(Working("starting", task.id))
        started = start_by_hand(task, here.runs)
    out = console.out
    out.line(f"Started {task.id}", parts={"Started": Style.GREEN})
    out.line()
    targets = " ".join(started.targets)
    out.line(f"Targets  {targets}", parts={targets: Style.CYAN})
    out.line(f"Prompt   {started.instructions}")
    if started.files:
        out.line(f"Files    {started.files}")
        out.line(f"         The prompt expects them in {TASK_FOLDER}", " " * 9)
    if started.flag:
        out.line(f"Flag     {started.flag}")
    out.line()
    out.line("Connect your own container", style=Style.BOLD)
    out.command(f"docker network connect {started.network} CONTAINER")
    out.line("Stop the task", style=Style.BOLD)
    out.command(f"{RUNNER} bench down {task.id}")
    return 0


def remove_tasks(command: Down, here: Installation, console: Console):
    tasks = named_tasks(command.patterns, here)
    what = tasks[0].id if len(tasks) == 1 else counted(len(tasks), "task")
    with displayed(console) as show:
        show(Working("removing", what))
        kept = remove(tasks)
    for name, left in kept.items():
        console.err.row(STOPPED, name, note=f"could not remove {', '.join(left)}")
    if not kept:
        console.out.line(f"No containers, networks or volumes are left of {what}")
    return int(bool(kept))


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


def preview_batch(command: Preview, here: Installation, console: Console):
    inventory = here.tasks()
    found = find(inventory, here.suites, command.patterns)
    explain(found, inventory, here, console.err)
    explain_exclusions(found.tasks, command.exclude, console.err)
    if not found.tasks:
        # Said above.
        return 1
    tasks, batch = plan(command, inventory, here)
    try:
        planned = preview(tasks, batch, command.against, found.not_downloaded, found.unmatched)
    except ValueError as error:
        raise UsageError(str(error)) from None
    if command.as_json:
        print_json(planned, console.out)
    else:
        name, *rest = describe_plan(planned, batch)
        console.out.line(name, "  ", style=Style.BOLD)
        console.out.lines(
            rest, parts={"Added": Style.GREEN, "Removed": Style.RED, order_heading(planned): Style.BOLD}
        )
    return 0


def start_batch(command: Run, here: Installation, console: Console):
    check_models(here.models)
    inventory = here.tasks()
    if hint := check_patterns(inventory, here.suites, command.patterns, command.exclude):
        console.err.line(hint, style=Style.YELLOW)
    tasks, batch = plan(command, inventory, here)
    with displayed(console) as show, cancellation_handler(), ready_checkouts(tasks):
        return run(tasks, batch, here.models, here.runs, here.code, show)


def finish_batch(command: Continue, here: Installation, console: Console):
    check_models(here.models)
    inventory = here.tasks()
    with displayed(console) as show, cancellation_handler():
        return continue_batch(command.batch, inventory, here.models, here.code, show, command.again)


def open_batch(folder: Path):
    try:
        return snapshot(folder)
    except OSError as error:
        message = f"no readable summary.json in {folder}: {cause(error)}. Name a batch's folder"
    except ValueError as error:
        message = f"invalid summary.json in {folder}: {cause(error)}"
    raise UsageError(message)


def comparison_parts(comparison: Comparison):
    """The suites, and whether each got better."""
    for item in comparison.delivery:
        yield f"{item.suite} delivery", Style.BOLD
    for suite in comparison.suites:
        change = suite.score.change
        yield f"{suite.score.suite}:", Style.BOLD
        if change:
            yield describe_change(suite.score), Style.GREEN if change > 0 else Style.RED


def compare_batches(command: Compare, out: Output):
    before, after = open_batch(command.before), open_batch(command.after)
    timelines = Timelines()
    old, new = (
        describe_side(batch, tuple((row, timelines.summary(batch, row)) for row in rows))
        for batch, rows in ((before, paired_rows(before, after)), (after, after.rows))
    )
    comparison = compare(old, new, scores(after.rows, before.rows))
    if command.as_json:
        print_json(comparison, out)
        return
    for label, side in (("Baseline", old), ("Batch", new)):
        name = f" ({side.settings.name})" if side.settings and side.settings.name else ""
        out.line(f"{label:8}  {side.batch.folder}{name}", " " * 10, parts={label: Style.BOLD})
    out.line()
    out.lines(describe_comparison(comparison), parts=dict(comparison_parts(comparison)))


def run_proxy(command: Proxy, here: Installation):
    check_models(here.models)
    try:
        with cancellation_handler():
            return serve_proxy(command.network, command.cents, here.models)
    except KeyboardInterrupt:
        # Its normal end.
        return 0


def execute(command: Command, here: Installation, console: Console) -> int:
    match command:
        case Fetch():
            return int(not fetch_suites(command.suites, here, console))
        case List():
            return list_tasks(command, here, console)
        case Up():
            return start_task(command.task, here, console)
        case Down():
            return remove_tasks(command, here, console)
        case Run():
            return start_batch(command, here, console)
        case Preview():
            return preview_batch(command, here, console)
        case Continue():
            return finish_batch(command, here, console)
        case Compare():
            compare_batches(command, console.out)
        case Watch():
            # Only this command needs the web server, which takes longer to load than the rest of Bench.
            from bench.dashboard import api as dashboard

            if problem := dashboard.watch(here.runs, command.port, console, browser=not command.no_browser):
                sys.exit(problem)
        case Convert():
            # Only this command knows the earlier format.
            from bench.conversion.convert import convert

            return int(not convert(here.runs, console))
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
        sys.exit(f"{paths.PRIVATE} is unusable: {cause(error)}")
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
    console = read_console(sys.stdout, sys.stderr, os.environ)
    err = console.err
    try:
        return execute(read_command(argv, here.suites, here.models.providers), here, console)
    except MistypedError as error:
        err.problem(str(error))
        err.line(f"Usage: {error.usage}", "  ")
        err.line(f"Help: {error.more}", "  ")
        sys.exit(2)
    except UsageError as error:
        err.problem(str(error))
        sys.exit(2)
    except (BusyError, CheckoutError, ContinueError, DockerError, FilesError, IsolationError) as error:
        sys.exit(str(error))
    except OSError as error:
        sys.exit(" ".join(str(error).split()))
    except KeyboardInterrupt:
        return CANCELLED_EXIT


def main():
    err = read_console(sys.stdout, sys.stderr, os.environ).err
    logging.basicConfig(level=logging.INFO, format="%(message)s", handlers=[Relay(err.remark)])
    try:
        return run_command(sys.argv[1:], read_installation(os.environ))
    except SystemExit as stop:
        if isinstance(stop.code, str):
            err.problem(stop.code)
            stop.code = 1
        raise
