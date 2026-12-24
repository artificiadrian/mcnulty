import argparse
import os
import signal
import sys
from pathlib import Path
from types import FrameType

from openai import OpenAIError
from pydantic import BaseModel, ValidationError

from mcnulty.agent import Limits, StopReason, check_report_path, run
from mcnulty.kernel import PR_SET_DUMPABLE, prctl
from mcnulty.providers import access
from mcnulty.providers.clients import CLIENTS
from mcnulty.providers.registry import model_ids
from mcnulty.providers.selection import DEFAULT_ID, Model, choose, default_efforts
from mcnulty.worker import session


class Arguments(BaseModel, frozen=True, extra="forbid"):
    task: str | None
    """The task text, `-` for stdin, or None to read `prompt`."""
    prompt: Path
    out: Path
    model: Model
    limits: Limits


DEFAULTS = Limits()


def parse_args(argv: list[str]):
    parser = argparse.ArgumentParser(
        description="Work on one task with a persistent Python interpreter on this machine.",
        argument_default=argparse.SUPPRESS,
    )
    _ = parser.add_argument("task", nargs="?", help="task text, or - to read it from stdin")
    _ = parser.add_argument(
        "--prompt", type=Path, default=Path("/task/prompt.md"), help="task file, read when no task is given"
    )
    _ = parser.add_argument("--out", type=Path, default=Path("/out"), help="folder for the trace and report")
    _ = parser.add_argument(
        "--model",
        default=DEFAULT_ID,
        help=f"one of {', '.join(model_ids())} (default {DEFAULT_ID})",
    )
    efforts = ", ".join(f"{effort} for {model}" for model, effort in default_efforts().items())
    _ = parser.add_argument(
        "--effort", default="", help=f"reasoning effort (default the model's own: {efforts})"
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
                "model": choose(str(fields.pop("model")), str(fields.pop("effort"))),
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


def model_access(model: Model):
    """Base URL and key for the model's provider. Bench writes them to a file so the agent's shell cannot
    read them from the environment; McNulty deletes the file and falls back to the environment when it is
    absent, as in local or hand-started use."""
    path = Path(access.HARNESS_MODEL_PATH)
    if path.is_file(follow_symlinks=False):
        config = access.HarnessModel.model_validate_json(path.read_text(encoding="utf-8"))
        path.unlink()
        proxy = config.providers.get(model.provider_name)
        if proxy is None:
            message = f"no proxy access for {model.provider_name}"
            raise SystemExit(message)
        return proxy.base_url, proxy.key
    key = os.environ.get(model.key_variable)
    if not key:
        message = f"{model.key_variable} is not set"
        raise SystemExit(message)
    return os.environ.get(model.provider.url_variable) or model.provider.base_url, key


def connect(model: Model):
    """Opens the provider's SDK client against Bench's proxy."""
    base_url, key = model_access(model)
    return CLIENTS[model.provider_name](base_url, key)


def harden():
    """Model code runs as the controller's user. Not dumpable, the controller's memory and environment,
    which hold the provider key, are closed to it on Linux. The interpreter's exec makes it dumpable again."""
    if sys.platform == "linux":
        _ = prctl(PR_SET_DUMPABLE, 0)


def main():
    harden()
    args = parse_args(sys.argv[1:])
    terminate = cancellation_handler()
    _ = signal.signal(signal.SIGINT, terminate)
    _ = signal.signal(signal.SIGTERM, terminate)
    task = read_task(args)
    args.out.mkdir(parents=True, exist_ok=True)
    check_report_path(args.out)
    try:
        with connect(args.model) as respond, session(args.out / "workspace") as execute:
            reason = run(respond, args.model, task, args.out, args.limits, execute)
    except OpenAIError as error:
        # The run has recorded its end. The client already retried, so a traceback would add nothing.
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
