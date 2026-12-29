import argparse
import os
import signal
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from difflib import get_close_matches
from pathlib import Path
from types import FrameType
from typing import NoReturn, final, override

from pydantic import ValidationError

from mcnulty.agent import run
from mcnulty.kernel.linux import PR_SET_DUMPABLE, prctl
from mcnulty.limits import Limits
from mcnulty.model import RequestFailed, StopReason, describe
from mcnulty.providers.access import HARNESS_MODEL_PATH, Access, HarnessModel
from mcnulty.providers.base import Effort, Provider
from mcnulty.providers.clients import connect
from mcnulty.providers.registry import PROVIDERS
from mcnulty.providers.selection import Selection, default_selections, select
from mcnulty.report import prepare
from mcnulty.terminal import Style, paint, say
from mcnulty.worker import SessionError, session

DEFAULT_ID = "openai/gpt-6-luna"
DEFAULTS = Limits()


class Options(argparse.Namespace):
    """The options as typed, with their defaults, before the model is looked up."""

    task: str | None = None
    prompt: Path = Path("/task/instructions.md")
    out: Path = Path("/out")
    model: str = DEFAULT_ID
    effort: Effort | None = None
    turns: int = DEFAULTS.turns
    minutes: int | None = DEFAULTS.minutes
    usd: float | None = DEFAULTS.usd
    compact_at: int | None = None


@dataclass(frozen=True, slots=True)
class Arguments:
    task: str | None
    """The task text, `-` for stdin, or None to read `prompt`."""
    prompt: Path
    out: Path
    selection: Selection
    limits: Limits
    compact_at: int
    """Tokens of context after which the conversation is shortened."""


EXAMPLE = """\
  docker run --rm -it --shm-size 256m -e OPENAI_API_KEY \\
    --add-host host.docker.internal:host-gateway \\
    -v "$PWD/runs/first:/out" mcnulty:local \\
    "Test http://host.docker.internal:3000 for broken access control." \\
    --minutes 30 --usd 5""".splitlines()


def refuse_usage(problem: str) -> NoReturn:
    """End with the problem, the shortest usage and where the rest is explained."""
    usage, more = "mcnulty TASK", "docker run --rm mcnulty:local --help"
    say(problem, Style.RED)
    say(f"Usage: {usage}", parts={usage: Style.CYAN})
    say(f"Help: {more}", parts={more: Style.CYAN})
    raise SystemExit(2)


@final
class Parser(argparse.ArgumentParser):
    @override
    def format_help(self, formatter: argparse.HelpFormatter | None = None):
        example = "\n".join(paint(line, Style.CYAN, sys.stdout) for line in EXAMPLE)
        return f"{paint('Example:', Style.BOLD, sys.stdout)}\n{example}\n\n" + super().format_help(formatter)

    @override
    def error(self, message: str) -> NoReturn:
        refuse_usage(message)


def suggestion(typed: str, known: Iterable[str]):
    """Asks whether the user meant the most similar name. Empty when none is similar."""
    close = get_close_matches(typed, tuple(known), n=1)
    return f" Did you mean {close[0]}?" if close else ""


def positive(text: str):
    if not text.isdecimal() or int(text) < 1:
        message = f"{text!r} is not a whole number above 0"
        raise argparse.ArgumentTypeError(message)
    return int(text)


def effort(text: str):
    if text not in tuple(Effort):
        message = f"{text!r} is not one of {', '.join(Effort)}.{suggestion(text, Effort)}"
        raise argparse.ArgumentTypeError(message)
    return Effort(text)


def parse_args(argv: list[str], providers: Iterable[Provider]):
    choices = default_selections(providers)
    parser = Parser(
        prog="mcnulty",
        usage="mcnulty TASK [options]",
        description="Work on one task with a persistent Python interpreter on this machine.",
        argument_default=argparse.SUPPRESS,
    )
    _ = parser.add_argument("task", nargs="?", metavar="TASK", help="task text, or - to read it from stdin")
    _ = parser.add_argument("--prompt", type=Path, help="task file, read when no task is given")
    _ = parser.add_argument("--out", type=Path, help="folder for the trace and report")
    _ = parser.add_argument(
        "--model",
        help=f"one of {', '.join(choice.id for choice in choices)} (default {DEFAULT_ID})",
    )
    efforts = ", ".join(f"{choice.effort} for {choice.id}" for choice in choices)
    _ = parser.add_argument(
        "--effort", type=effort, help=f"reasoning effort (default the model's own: {efforts})"
    )
    _ = parser.add_argument("--turns", type=int, help=f"model turns (default {DEFAULTS.turns})")
    _ = parser.add_argument(
        "--minutes", type=int, help="stop after this many minutes, also during a model request (default none)"
    )
    _ = parser.add_argument("--usd", type=float, help="stop between turns at this spending (default none)")
    sizes = ", ".join(f"{choice.model.compact_at:,} for {choice.id}" for choice in choices)
    _ = parser.add_argument(
        "--compact-at",
        type=positive,
        metavar="TOKENS",
        help=f"shorten the context to notes and chosen calls after this many tokens (default {sizes})",
    )
    options = parser.parse_args(argv, Options())
    models = [choice.id for choice in choices]
    if options.model not in models:
        meant = suggestion(options.model, models)
        parser.error(f"unknown model {options.model!r}.{meant} Models: {', '.join(models)}")
    try:
        selection = select(choices, options.model, options.effort)
        return Arguments(
            task=options.task,
            prompt=options.prompt,
            out=options.out,
            selection=selection,
            limits=Limits(turns=options.turns, minutes=options.minutes, usd=options.usd),
            compact_at=options.compact_at or selection.model.compact_at,
        )
    except ValidationError as error:
        parser.error(f"--{describe(error)}")
    except ValueError as error:
        parser.error(str(error))


def cancellation_handler():
    # A wrapper may forward a signal twice. The second must not interrupt the run's own ending.
    cancelled = False

    def cancel(_signum: int, _frame: FrameType | None):
        nonlocal cancelled
        if not cancelled:
            cancelled = True
            raise KeyboardInterrupt

    return cancel


def read_task(args: Arguments):
    """Stops the command when there is no task or its file cannot be read."""
    if args.task is None:
        try:
            task = args.prompt.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            if args.prompt == Options.prompt and isinstance(error, FileNotFoundError):
                refuse_usage(f"no task: give it as the first argument, or mount a file at {args.prompt}")
            reason = error.strerror if isinstance(error, OSError) else "it is not UTF-8 text"
            message = f"cannot read the task from {args.prompt}: {reason}. Give --prompt a readable text file"
            raise SystemExit(message) from None
    else:
        task = sys.stdin.read() if args.task == "-" else args.task
    if not task.strip():
        refuse_usage("the task is empty")
    return task


def prepare_output(out: Path):
    """`prepare`, with a problem as one line."""
    try:
        prepare(out)
    except OSError as error:
        match error:
            case OSError(filename=str(where)):
                pass
            case _:
                where = str(out)
        fix = "Use an empty, writable folder for each run"
        message = f"unusable output folder: {where}: {error.strerror}. {fix}"
        raise SystemExit(message) from None


def give_to_owner(folder: Path):
    """Hand the run's files to the owner of the output folder, so a folder mounted from a Linux host stays
    readable there. Only root can, and a folder owned by root needs nothing."""
    owner = folder.stat()
    if os.geteuid() != 0 or owner.st_uid == 0:
        return
    for path in (folder, *folder.rglob("*")):
        os.chown(path, owner.st_uid, owner.st_gid, follow_symlinks=False)


def read_access(provider: Provider, file: Path, environ: Mapping[str, str]):
    """Bench writes `file` so the agent's shell cannot read the access from the environment. It is deleted
    here. Without it, as in local or hand-started use, the environment decides."""
    if file.is_file(follow_symlinks=False):
        try:
            config = HarnessModel.model_validate_json(file.read_text(encoding="utf-8"))
            file.unlink()
        except (OSError, ValidationError) as error:
            reason = describe(error) if isinstance(error, ValidationError) else error.strerror
            message = f"{file} is unusable: {reason}. Whoever started this container has to write it again"
            raise SystemExit(message) from None
        if provider.name not in config.providers:
            message = f"no proxy access for {provider.name}"
            raise SystemExit(message)
        return config.providers[provider.name]
    key = environ.get(provider.key_variable)
    if not key:
        message = f"{provider.key_variable} is not set. Add -e {provider.key_variable} to docker run"
        raise SystemExit(message)
    return Access(base_url=environ.get(provider.url_variable) or provider.base_url, key=key)


def harden():
    """Model code runs as the controller's user. Not dumpable, the controller's memory and environment,
    which hold the provider key, are closed to it on Linux. The interpreter's exec makes it dumpable again."""
    if sys.platform == "linux":
        _ = prctl(PR_SET_DUMPABLE, 0)


def describe_run(selection: Selection, limits: Limits):
    """What the run uses and the most it may take."""
    ceilings = [f"{limits.turns} turn{'s' if limits.turns > 1 else ''}"]
    if limits.minutes:
        ceilings.append(f"{limits.minutes} minute{'s' if limits.minutes > 1 else ''}")
    if limits.usd:
        ceilings.append(f"${limits.usd:.2f}" if limits.usd >= 0.01 else f"${limits.usd:g}")
    return f"{selection.id}, {selection.effort} effort, at most {', '.join(ceilings)}"


def point_to_files(out: Path):
    """Say where the run's files are. The model can have put a link in their place."""
    for name, file in (("Report", out / "workspace/report.md"), ("Trace", out / "trace.jsonl")):
        if file.is_file(follow_symlinks=False):
            say(f"{name:6}  {file}", parts={str(file): Style.CYAN})


def main():
    try:
        work()
    except SystemExit as stop:
        if isinstance(stop.code, str):
            say(stop.code, Style.RED)
            stop.code = 1
        raise
    except KeyboardInterrupt:
        # Before or after the run, which records its own cancellation.
        raise SystemExit(130) from None


def work():
    harden()
    args = parse_args(sys.argv[1:], PROVIDERS)
    terminate = cancellation_handler()
    _ = signal.signal(signal.SIGINT, terminate)
    _ = signal.signal(signal.SIGTERM, terminate)
    task = read_task(args)
    prepare_output(args.out)
    provider = args.selection.provider
    access = read_access(provider, Path(HARNESS_MODEL_PATH), os.environ)
    say(describe_run(args.selection, args.limits), parts={args.selection.id: Style.BOLD})
    try:
        with connect(provider, access) as respond, session(args.out / "workspace") as execute:
            try:
                reason = run(respond, args.selection, task, args.out, args.limits, execute, args.compact_at)
            finally:
                # The run has recorded its end. A signal now would only interrupt the cleanup.
                _ = signal.signal(signal.SIGINT, signal.SIG_IGN)
                _ = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    except RequestFailed as error:
        say()
        point_to_files(args.out)
        # The run has recorded its end, so a traceback would add nothing.
        message = f"model request failed: {' '.join(str(error).split())}"
        raise SystemExit(message) from error
    except SessionError as error:
        message = f"the Python interpreter for model code did not start: {error}. Try a new container"
        raise SystemExit(message) from None
    finally:
        if args.out.is_dir(follow_symlinks=False):
            give_to_owner(args.out)
    say()
    if reason is not StopReason.COMPLETED:
        say(f"Stopped: {reason.words}", Style.RED)
    point_to_files(args.out)
    if reason is StopReason.CANCELLED:
        raise SystemExit(130)
    if reason is StopReason.ERROR:
        raise SystemExit(1)
