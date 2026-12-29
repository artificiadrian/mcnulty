"""Challenges and proxies started by hand, to work on a task or a harness without a batch."""

import logging
import shutil
import subprocess
import sys
import tarfile
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from bench.contract import INSTRUCTIONS
from bench.docker import DockerError, check_engine
from bench.execution.cleanup import down, start_clean, sweep
from bench.execution.compose import read_blueprint, up
from bench.execution.evidence import Failures
from bench.execution.images import build_proxy
from bench.execution.model_proxy import (
    PROXY_HOST,
    ModelSource,
    ProxyAccess,
    create_proxy,
    harness_variables,
    stop_proxy,
)
from bench.execution.names import Names, run_names
from bench.execution.runner import clean_up
from bench.execution.servers import start_server
from bench.locks import BusyError, exclusive
from bench.suites.files import pack
from bench.suites.prompts import task_prompt
from bench.suites.suite import Task

logger = logging.getLogger(__name__)

MANUAL_PORT = 8000
"""The port for a hand-started machine. An automated run picks a random one."""


def save_files(task: Task, work_dir: Path):
    """Replace what an earlier start left."""
    folder = work_dir / "files"
    with suppress(FileNotFoundError):
        shutil.rmtree(folder)
    if task.files:
        with tempfile.TemporaryFile() as archive:
            pack(task.files, archive)
            with tarfile.open(fileobj=archive) as packed:
                packed.extractall(folder, filter="data")


@dataclass(frozen=True, slots=True)
class StartedByHand:
    """What the user needs to work on a task."""

    targets: tuple[str, ...]
    instructions: Path
    files: Path | None
    """What the task text expects in the harness's task folder."""
    flag: str
    """Empty for a task without one."""
    network: str


def start_by_hand(task: Task, runs: Path):
    if task.suite.services is None:
        sys.exit(f"{task.id} has no services to start. Use: uv run bench run {task.id} --image IMAGE")
    work_dir = runs / "up" / task.id
    work_dir.mkdir(parents=True, exist_ok=True)
    with exclusive(task.project, wait=False):
        check_engine()
        names = Names(task.project)
        start_clean(names)
        try:
            challenge = up(task, names, read_blueprint(task, names), work_dir)
            prompt = task_prompt(task, challenge.endpoints)
            _ = (work_dir / INSTRUCTIONS).write_text(prompt, encoding="utf-8")
            save_files(task, work_dir)
        except BaseException:
            if left := down(names):
                logger.warning("%s: cleanup left %s", task.id, ", ".join(left))
            raise
    return StartedByHand(
        targets=tuple(endpoint.address for endpoint in challenge.endpoints),
        instructions=work_dir / INSTRUCTIONS,
        files=work_dir / "files" if task.files else None,
        flag=challenge.flag,
        network=challenge.network,
    )


def remove_copy(names: Names):
    try:
        with exclusive(names.project, wait=False):
            return down(names)
    except BusyError as error:
        return [str(error)]


def remove(tasks: list[Task]):
    """Remove the copies of the tasks started by hand, and what killed runs left. Returns what is still there,
    by task."""
    sweep()
    kept: dict[str, list[str]] = {}
    for project, task in {task.project: task for task in tasks}.items():
        if left := remove_copy(Names(project)):
            kept[task.id] = left
    return kept


def serve_proxy(network: str, cents: int, models: ModelSource):
    """Run a model proxy on `network` for a machine started by hand, until Ctrl-C.

    The settings go to stderr and the proxy's record to stdout, so the record can be redirected to a file.
    """
    access = ProxyAccess(MANUAL_PORT)
    # Named like a run, so `sweep` finds what a killed proxy left.
    names = run_names("bench-proxy")
    with exclusive(f"bench-proxy-{network}", wait=False), exclusive(names.project, wait=False):
        # A proxy that was killed still answers to the same host name on the network, with another token.
        sweep()
        image = build_proxy()
        try:
            create_proxy(names.proxy, cents, access, models.settings, image=image)
            start_server(names.proxy, network, PROXY_HOST, access.port)
            print(f"Give the machine these settings and put it on {network}:", file=sys.stderr)
            settings = harness_variables(models.providers, access.url, access.token)
            print("  " + " ".join(f"-e {key}={value}" for key, value in settings.items()), file=sys.stderr)
            print("Ctrl-C stops the proxy.", file=sys.stderr, flush=True)
            # In its own session, so Ctrl-C ends the record only once the proxy has written the last replies.
            command = ["docker", "logs", "-f", names.proxy]
            with subprocess.Popen(command, start_new_session=True) as record:
                try:
                    return record.wait()
                finally:
                    try:
                        stop_proxy(names.proxy)
                    except DockerError:
                        # The record would go on as long as the proxy does.
                        record.kill()
                        raise
        finally:
            failures = Failures()
            clean_up(names, failures)
            if failures.details:
                raise DockerError("; ".join(failures.details))
