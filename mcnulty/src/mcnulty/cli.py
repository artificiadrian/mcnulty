import argparse
import os
import signal
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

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
from mcnulty.worker import session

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
    fresh_starts: int = 0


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
    fresh_starts: int
    """How many shortenings at most leave the model without its notes in view."""


def positive(text: str):
    number = int(text)
    if number < 1:
        raise ValueError(text)
    return number


def count(text: str):
    number = int(text)
    if number < 0:
        raise ValueError(text)
    return number


def parse_args(argv: list[str], providers: Iterable[Provider]):
    choices = default_selections(providers)
    parser = argparse.ArgumentParser(
        prog="mcnulty",
        description="Work on one task with a persistent Python interpreter on this machine.",
        argument_default=argparse.SUPPRESS,
    )
    _ = parser.add_argument("task", nargs="?", help="task text, or - to read it from stdin")
    _ = parser.add_argument("--prompt", type=Path, help="task file, read when no task is given")
    _ = parser.add_argument("--out", type=Path, help="folder for the trace and report")
    _ = parser.add_argument(
        "--model",
        help=f"one of {', '.join(choice.id for choice in choices)} (default {DEFAULT_ID})",
    )
    efforts = ", ".join(f"{choice.effort} for {choice.id}" for choice in choices)
    _ = parser.add_argument(
        "--effort", type=Effort, help=f"reasoning effort (default the model's own: {efforts})"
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
    _ = parser.add_argument(
        "--fresh-starts",
        type=count,
        metavar="N",
        help="clear the context up to N times, spread over the turns, when it would be shortened, and only "
        + "say where the notes are (default 0)",
    )
    options = parser.parse_args(argv, Options())
    try:
        selection = select(choices, options.model, options.effort)
        return Arguments(
            task=options.task,
            prompt=options.prompt,
            out=options.out,
            selection=selection,
            limits=Limits(turns=options.turns, minutes=options.minutes, usd=options.usd),
            compact_at=options.compact_at or selection.model.compact_at,
            fresh_starts=options.fresh_starts,
        )
    except ValidationError as error:
        parser.error(describe(error))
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
    if args.task == "-":
        return sys.stdin.read()
    if args.task is not None:
        return args.task
    return args.prompt.read_text(encoding="utf-8")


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
        config = HarnessModel.model_validate_json(file.read_text(encoding="utf-8"))
        file.unlink()
        if provider.name not in config.providers:
            message = f"no proxy access for {provider.name}"
            raise SystemExit(message)
        return config.providers[provider.name]
    key = environ.get(provider.key_variable)
    if not key:
        message = f"{provider.key_variable} is not set"
        raise SystemExit(message)
    return Access(base_url=environ.get(provider.url_variable) or provider.base_url, key=key)


def harden():
    """Model code runs as the controller's user. Not dumpable, the controller's memory and environment,
    which hold the provider key, are closed to it on Linux. The interpreter's exec makes it dumpable again."""
    if sys.platform == "linux":
        _ = prctl(PR_SET_DUMPABLE, 0)


def main():
    harden()
    args = parse_args(sys.argv[1:], PROVIDERS)
    terminate = cancellation_handler()
    _ = signal.signal(signal.SIGINT, terminate)
    _ = signal.signal(signal.SIGTERM, terminate)
    task = read_task(args)
    prepare(args.out)
    provider = args.selection.provider
    access = read_access(provider, Path(HARNESS_MODEL_PATH), os.environ)
    try:
        with connect(provider, access) as respond, session(args.out / "workspace") as execute:
            try:
                reason = run(
                    respond,
                    args.selection,
                    task,
                    args.out,
                    args.limits,
                    execute,
                    args.compact_at,
                    args.fresh_starts,
                )
            finally:
                # The run has recorded its end. A signal now would only interrupt the cleanup.
                _ = signal.signal(signal.SIGINT, signal.SIG_IGN)
                _ = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    except RequestFailed as error:
        # The run has recorded its end, so a traceback would add nothing.
        message = f"model request failed: {' '.join(str(error).split())}"
        raise SystemExit(message) from error
    finally:
        if args.out.is_dir(follow_symlinks=False):
            give_to_owner(args.out)
    if reason is not StopReason.COMPLETED:
        print(f"stopped: {reason}", file=sys.stderr)
    if reason is StopReason.CANCELLED:
        raise SystemExit(130)
    if reason is StopReason.ERROR:
        raise SystemExit(1)
