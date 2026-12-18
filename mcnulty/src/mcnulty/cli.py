import argparse
import os
import signal
import sys
from pathlib import Path
from types import FrameType

from openai import OpenAI
from pydantic import BaseModel, ValidationError

from mcnulty.agent import Limits, StopReason, run
from mcnulty.model import Endpoint
from mcnulty.providers import Model, model_ids
from mcnulty.worker import session


class Arguments(BaseModel, frozen=True):
    task: str | None
    """The task text, `-` for stdin, or None to read `prompt`."""
    prompt: Path
    out: Path
    model: Model
    limits: Limits


DEFAULTS = Limits()
DEFAULT_MODEL = Model()


def parse_args(argv: list[str]):
    parser = argparse.ArgumentParser(
        description="Work on one task with a persistent Python interpreter on this machine.",
        argument_default=argparse.SUPPRESS,
    )
    _ = parser.add_argument("task", nargs="?", help="task text, or - to read it from stdin")
    _ = parser.add_argument(
        "--prompt", type=Path, default=Path("/task/prompt.md"), help="task file, read when no task is given"
    )
    _ = parser.add_argument("--out", type=Path, default=Path("/out"), help="folder for the trace and answer")
    _ = parser.add_argument(
        "--model",
        default=DEFAULT_MODEL.id,
        help=f"one of {', '.join(model_ids())} (default {DEFAULT_MODEL.id})",
    )
    _ = parser.add_argument(
        "--effort", default=DEFAULT_MODEL.effort, help=f"reasoning effort (default {DEFAULT_MODEL.effort})"
    )
    _ = parser.add_argument("--turns", type=int, help=f"model turns (default {DEFAULTS.turns})")
    _ = parser.add_argument("--minutes", type=int, help="stop between turns after this time (default none)")
    _ = parser.add_argument("--usd", type=float, help="stop between turns at this spending (default none)")
    fields: dict[str, object] = vars(parser.parse_args(argv))
    try:
        return Arguments.model_validate(
            {
                "task": fields.pop("task", None),
                "prompt": fields.pop("prompt"),
                "out": fields.pop("out"),
                "model": {"id": fields.pop("model"), "effort": fields.pop("effort")},
                "limits": fields,
            }
        )
    except ValidationError as error:
        parser.error(str(error))


def cancellation_handler():
    # A wrapper may forward a signal twice. Leave the handler installed throughout cleanup.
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


def connect(model: Model):
    """The model's provider, or Bench's proxy when OPENAI_BASE_URL names it. The proxy takes every
    provider's models with OPENAI_API_KEY, and needs the whole id to know the provider."""
    if os.environ.get("OPENAI_BASE_URL"):
        return Endpoint(OpenAI(), model.id)
    provider = model.provider
    key = os.environ.get(provider.key_variable)
    if not key:
        message = f"{provider.key_variable} is not set"
        raise SystemExit(message)
    return Endpoint(OpenAI(base_url=provider.base_url, api_key=key), model.name)


def main():
    args = parse_args(sys.argv[1:])
    terminate = cancellation_handler()
    _ = signal.signal(signal.SIGINT, terminate)
    _ = signal.signal(signal.SIGTERM, terminate)
    task = read_task(args)
    try:
        with connect(args.model) as endpoint, session(args.out / "workspace") as execute:
            reason = run(endpoint, args.model, task, args.out, args.limits, execute)
    finally:
        if args.out.is_dir():
            give_to_owner(args.out)
    if reason is StopReason.COMPLETED:
        print((args.out / "answer.txt").read_text(encoding="utf-8"))
    else:
        print(f"stopped: {reason}", file=sys.stderr)
    if reason is StopReason.CANCELLED:
        raise SystemExit(130)
    if reason is StopReason.ERROR:
        raise SystemExit(1)
