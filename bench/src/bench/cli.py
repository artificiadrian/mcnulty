import argparse
import datetime
import fnmatch
import hashlib
import logging
import math
import os
import secrets
import signal
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from itertools import product
from pathlib import Path
from types import FrameType

from catalog import PROVIDERS

from bench.comparison import describe_comparison
from bench.dashboard import api as dashboard
from bench.dashboard.report import Library, read_settings, settings_changes
from bench.docker import DockerError, child_environment
from bench.execution.resources import (
    Images,
    build_images,
    build_proxy,
    create_proxy,
    down,
    proxy_settings,
    read_salt,
    remove_manual_proxy,
    start_clean,
    start_proxy,
    up,
)
from bench.execution.runner import run_task, task_prompt
from bench.locks import BusyError, batch_lock, exclusive
from bench.proxy.config import upstreams
from bench.results import (
    CANCELLED_EXIT,
    SUMMARY,
    Batch,
    Revision,
    describe_scores,
    incomplete,
    save_summary,
    snapshot,
    unique_attempts,
    write_json,
)
from bench.suites.base import Answer, ComposeSuite, Status, Task
from bench.suites.registry import CHECKOUT_SUITES, SUITES

ROOT = Path(__file__).resolve().parents[2]
CHECKOUTS = ROOT / "checkouts"
RUNS = ROOT / "runs"
SALT_PATH = ROOT / ".salt"
KEY_VARIABLES = tuple(provider.key_variable for provider in PROVIDERS.values())


def fetch(name: str):
    """Check out the suite at its pinned commit, downloading only that commit."""
    pin = CHECKOUT_SUITES[name].pin
    target = CHECKOUTS / name
    git = ["git", "-C", str(target)]
    if not target.exists():
        target.mkdir(parents=True)
        subprocess.run([*git, "init", "-q"], check=True, text=True)
        subprocess.run([*git, "remote", "add", "origin", pin.url], check=True, text=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, check=False, text=True)
    if head.stdout.strip() != pin.commit:
        subprocess.run([*git, "fetch", "-q", "--depth", "1", "origin", pin.commit], check=True, text=True)
        subprocess.run([*git, "checkout", "-q", "--detach", pin.commit], check=True, text=True)
    print(f"{name}: {pin.commit[:8]}")


def all_tasks():
    return [task for name, suite in SUITES.items() for task in suite.tasks(CHECKOUTS / name)]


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


def selected(patterns: list[str], exclude: list[str] | None = None, *, preview: bool = False):
    inventory = all_tasks()
    if preview:
        for name in sorted(CHECKOUT_SUITES.keys() - {task.suite for task in inventory}):
            if any(fnmatch.fnmatchcase(name, pattern.partition("/")[0]) for pattern in patterns):
                print(f"no inventory for {name}. Run 'bench fetch {name}'", file=sys.stderr)
        for pattern in patterns:
            if not select(inventory, [pattern]):
                print(f"no task matches {pattern!r}", file=sys.stderr)
    tasks = select(inventory, patterns)
    for pattern in exclude or ():
        remaining = select(tasks, ["*"], [pattern])
        if preview and len(remaining) == len(tasks):
            print(f"--exclude {pattern!r} removed nothing", file=sys.stderr)
        tasks = remaining
    if not tasks:
        sys.exit(f"no task matches {' '.join(patterns)}; see `bench list`")
    return tasks


def start_by_hand(task: Task):
    suite, root = SUITES[task.suite], CHECKOUTS / task.suite
    if not isinstance(suite, ComposeSuite):
        sys.exit(f"{task.id} has no services to start. Use `bench run`.")
    work_dir = RUNS / "up" / task.id
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive(task.project, wait=False):
            start_clean(suite, root, task)
            try:
                challenge = up(suite, root, task, read_salt(SALT_PATH), work_dir)
                prompt = task_prompt(suite, root, task, list(challenge.endpoints))
                (work_dir / "prompt.md").write_text(prompt, encoding="utf-8")
            except BaseException:
                if left := down(suite, root, task):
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


def check_upstreams(parser: argparse.ArgumentParser):
    """Stops before any container starts when no provider key is set or a base URL is wrong."""
    try:
        found = upstreams(os.environ)
    except ValueError as error:
        parser.error(str(error))
    if not found:
        parser.error(f"set {' or '.join(KEY_VARIABLES)}")


def serve_proxy(network: str, cents: int):
    """Run a model proxy on `network` for a machine started by hand, until Ctrl-C.

    The settings go to stderr and the proxy's record to stdout, so the record can be redirected to a file.
    """
    name = f"bench-proxy-{network}"
    token = secrets.token_urlsafe(32)
    with exclusive(name, wait=False):
        image = build_proxy()
        label = f"bench.proxy-owner={secrets.token_hex(16)}"
        container = None
        try:
            container = create_proxy(name, cents, token, image=image, label=label)
            if not container:
                message = "docker create returned no proxy ID"
                raise RuntimeError(message)
            start_proxy(container, network)
            print(f"Give the machine these settings and put it on {network}:", file=sys.stderr)
            print(
                "  " + " ".join(f"-e {key}={value}" for key, value in proxy_settings(token).items()),
                file=sys.stderr,
            )
            print("Ctrl-C stops the proxy.", file=sys.stderr, flush=True)
            return subprocess.run(
                ["docker", "logs", "-f", container], env=child_environment(), check=False
            ).returncode
        finally:
            remove_manual_proxy(container, label)


def checkout_revision(name: str):
    root = CHECKOUTS / name
    # Git would otherwise walk up to the Bench repository.
    if not (root / ".git").exists():
        return None
    try:
        head = subprocess.run(
            ["git", "--git-dir=.git", "rev-parse", "--verify", "HEAD^{commit}"],
            cwd=root,
            capture_output=True,
            check=True,
            text=True,
            timeout=5,
        )
    except OSError, subprocess.SubprocessError:
        return None
    return head.stdout.strip() or None


def iter_sources(folder: Path, exclude: tuple[str, ...] = ()) -> Iterator[Path]:
    for path in sorted(folder.iterdir()):
        if path.name in exclude or path.name == "__pycache__":
            continue
        if path.is_dir(follow_symlinks=False):
            yield from iter_sources(path)
        elif path.suffix == ".py" or path.is_symlink():
            yield path


def source_revision(package: Path, *, exclude: tuple[str, ...] = ()):
    """Include local edits. Never publish a partial fingerprint for an unreadable package."""
    if not (package / "__init__.py").is_file(follow_symlinks=False):
        return None
    digest = hashlib.sha256()
    try:
        for path in iter_sources(package, exclude):
            if not path.is_file(follow_symlinks=False):
                return None
            digest.update(os.fsencode(path.relative_to(package)) + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    except OSError:
        return None
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class Plan:
    """Store one round, so previewing a large repeat count stays cheap."""

    tasks: tuple[Task, ...]
    repeat: int

    def __iter__(self):
        return product(range(1, self.repeat + 1), self.tasks)

    @property
    def attempts(self):
        return len(self.tasks) * self.repeat


def preview(tasks: list[Task], batch: Batch, against: Path | None):
    plan = Plan(tuple(tasks), batch.repeat)
    changes: list[str] = []
    if against is not None:
        # The saved summary already contains the entire plan. Recovery would create a lock file.
        try:
            rows = SUMMARY.validate_json((against / "summary.json").read_bytes())
        except OSError, ValueError:
            message = f"unreadable or invalid summary.json in {against}"
            raise ValueError(message) from None
        changes.append(f"Baseline attempts  {len(rows)}")
        old = {row.task for row in rows}
        new = {task.id for task in plan.tasks}
        changes.extend(f"Added {task}" for task in sorted(new - old))
        changes.extend(f"Removed {task}" for task in sorted(old - new))
        changes.extend(settings_changes(read_settings(against), batch))

    count = plan.attempts
    print(f"Attempts  {count}   Tasks  {len(plan.tasks)}   Rounds  {plan.repeat}")
    for suite, total in Counter(task.suite for task in plan.tasks).items():
        print(f"Attempts in {suite}  {total * plan.repeat}")
    dollars, cents = divmod(count * batch.cents, 100)
    print(f"Combined soft limit ${dollars}.{cents:02} (in-flight calls can exceed it)")
    print(f"Combined harness timeouts {count * batch.timeout:g}s")
    for line in changes:
        print(line if line.isprintable() else ascii(line))
    print("Order per round")
    for task in plan.tasks:
        print(f"  {task.id}")


def run(tasks: list[Task], batch: Batch, images: Images):
    run_dir = RUNS / datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S-%f")
    run_dir.mkdir(parents=True)
    print(f"logs in {run_dir}", flush=True)
    write_json(run_dir / "batch.json", asdict(batch))
    with exclusive(batch_lock(run_dir), wait=True):
        return run_batch(run_dir, tasks, batch, images)


def run_batch(run_dir: Path, tasks: list[Task], batch: Batch, images: Images):
    plan = Plan(tuple(tasks), batch.repeat)
    results = [incomplete(task, attempt, SUITES[task.suite], image=images.harness) for attempt, task in plan]
    save_summary(run_dir, results)
    for index, (attempt, task) in enumerate(plan):
        suite = SUITES[task.suite]
        result = run_task(
            suite,
            CHECKOUTS / task.suite,
            task,
            batch=batch,
            images=images,
            salt=read_salt(SALT_PATH) if suite.answer is Answer.FLAG else "",
            run_dir=run_dir / task.id / str(attempt),
            attempt=attempt,
        )
        results[index] = result
        save_summary(run_dir, results)
        print(f"{result.status:9} {result.seconds:7.0f}s  {result.task}  {result.detail[:120]}")
        if result.status is Status.CANCELLED:
            return CANCELLED_EXIT
    print(*describe_scores(results), sep="\n")
    return int(any(result.status not in (Status.PASS, Status.UNGRADED) for result in results))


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


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="bench", description="Run a harness against benchmarks.")
    commands = parser.add_subparsers(dest="command", required=True)

    fetch_parser = commands.add_parser("fetch", help="check out suites at their pinned commits")
    names = list(CHECKOUT_SUITES)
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
    options.add_argument("--repeat", type=int, default=1, help="runs per task")
    options.add_argument("--image", required=True, help="harness Docker image")
    options.add_argument("--timeout", type=float, default=3600, help="harness seconds per task")
    options.add_argument("--cents", type=int, default=1000, help="model spending soft limit per attempt")
    options.add_argument("--runtime", help="Docker runtime for the harness container, such as runsc")
    options.add_argument("--name", default="", help="what this batch tries, shown in the dashboard")

    run_parser = commands.add_parser(
        "run",
        parents=[options],
        help="run the harness on tasks, one after another",
        epilog="Arguments after -- go to the image's command. The harness reaches the model API "
        f"through Bench's proxy, which sends each model to its provider with {' or '.join(KEY_VARIABLES)} "
        "from this environment.",
    )
    preview_parser = commands.add_parser(
        "preview",
        parents=[options],
        help="show the run plan without launching or writing a batch",
        description="Example: bench preview arithmetic --image my-harness --repeat 2",
    )
    preview_parser.add_argument("--against", type=Path, help="compare with a saved batch folder")

    compare_parser = commands.add_parser("compare", help="compare two batches on the tasks both scored")
    compare_parser.add_argument("before", type=Path, help="folder under runs/")
    compare_parser.add_argument("after", type=Path, help="folder under runs/")

    watch_parser = commands.add_parser("watch", help="open the dashboard of all batches, also while one runs")
    watch_parser.add_argument("--port", type=int, default=dashboard.PORT)
    watch_parser.add_argument("--no-browser", action="store_true", help="only print the address")

    proxy_parser = commands.add_parser(
        "proxy",
        help="run the model proxy on a Docker network for a machine started by hand",
        epilog=f"The proxy uses {' and '.join(KEY_VARIABLES)} from this environment.",
    )
    proxy_parser.add_argument("--network", required=True, help="existing Docker network of the machine")
    proxy_parser.add_argument("--cents", type=int, default=1000, help="model spending cap")

    argv = sys.argv[1:]
    image_args: tuple[str, ...] = ()
    if argv and argv[0] in ("run", "preview") and "--" in argv:
        split = argv.index("--")
        image_args = tuple(argv[split + 1 :])
        argv = argv[:split]
    args = parser.parse_args(argv)
    if args.command == "fetch":
        for name in args.suites:
            fetch(name)
    elif args.command == "list":
        for task in select(all_tasks(), args.patterns):
            print(task.id)
    elif args.command == "up":
        matches = selected([args.task])
        if len(matches) != 1:
            up_parser.error("select exactly one task")
        start_by_hand(matches[0])
    elif args.command == "down":
        failed = False
        for task in selected(args.patterns):
            try:
                with exclusive(task.project, wait=False):
                    left = down(SUITES[task.suite], CHECKOUTS / task.suite, task)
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
    elif args.command == "watch":
        return dashboard.watch(RUNS, args.port, browser=not args.no_browser)
    elif args.command == "proxy":
        if args.cents <= 0:
            proxy_parser.error("--cents must be positive")
        check_upstreams(proxy_parser)
        try:
            with cancellation_handler():
                return serve_proxy(args.network, args.cents)
        except KeyboardInterrupt:
            return 0
        except (BusyError, RuntimeError) as error:
            sys.exit(str(error))
    elif args.command in ("run", "preview"):
        planning = args.command == "preview"
        command = preview_parser if planning else run_parser
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            command.error("--timeout must be positive and finite")
        if args.cents <= 0:
            command.error("--cents must be positive")
        if args.repeat <= 0:
            command.error("--repeat must be positive")
        if not planning:
            check_upstreams(run_parser)
        tasks = selected(args.patterns, args.exclude, preview=planning)
        try:
            unique_attempts(tuple(incomplete(task, 1, SUITES[task.suite]) for task in tasks))
        except ValueError:
            command.error("selected tasks have invalid or duplicate IDs")
        suites = sorted({task.suite for task in tasks} & CHECKOUT_SUITES.keys())
        batch = Batch(
            args.image,
            image_args,
            args.cents,
            args.timeout,
            args.repeat,
            args.name,
            runtime=args.runtime or "",
            revisions=tuple(Revision(name, checkout_revision(name)) for name in suites),
            runner_revision=source_revision(
                ROOT / "src/bench", exclude=("comparison.py", "dashboard", "delivery.py", "page")
            ),
            pricing_revision=source_revision(ROOT.parent / "catalog/src/catalog"),
        )
        if planning:
            try:
                preview(tasks, batch, args.against)
            except ValueError as error:
                command.error(str(error))
            return 0
        try:
            with cancellation_handler():
                images = build_images(batch.image)
                return run(tasks, batch, images)
        except DockerError as error:
            sys.exit(str(error))
        except KeyboardInterrupt:
            return CANCELLED_EXIT
