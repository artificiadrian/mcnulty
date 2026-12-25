"""Challenges and proxies started by hand, to work on a task or a harness without a batch."""

import secrets
import subprocess
import sys
from pathlib import Path

from bench.docker import CLEANUP_SECONDS, DockerError, check_engine, docker
from bench.execution.cleanup import down, start_clean, sweep
from bench.execution.compose import read_blueprint, up
from bench.execution.images import build_proxy
from bench.execution.model_proxy import ModelSource, ProxyAccess, create_proxy, start_proxy
from bench.execution.names import Names
from bench.execution.runner import task_prompt
from bench.locks import BusyError, exclusive
from bench.proxy.config import MANUAL_PORT, harness_variables
from bench.suites.suite import Task


def start_by_hand(task: Task, runs: Path, salt: str):
    if task.suite.services is None:
        sys.exit(f"{task.id} has no services to start. Use `bench run`.")
    work_dir = runs / "up" / task.id
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive(task.project, wait=False):
            check_engine()
            names = Names(task.project)
            start_clean(names)
            try:
                challenge = up(task, names, read_blueprint(task, names, salt), work_dir)
                prompt = task_prompt(task, challenge.endpoints)
                _ = (work_dir / "prompt.md").write_text(prompt, encoding="utf-8")
            except BaseException:
                if left := down(names):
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


def remove_copy(names: Names):
    try:
        with exclusive(names.project, wait=False):
            return down(names)
    except BusyError as error:
        return [str(error)]


def remove(tasks: list[Task]):
    """Remove the copies of the tasks started by hand, and what killed runs left. Returns whether every copy
    is gone."""
    try:
        sweep()
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return False
    clean = True
    for project, task in {task.project: task for task in tasks}.items():
        if left := remove_copy(Names(project)):
            clean = False
            print(f"{task.id}: could not remove {', '.join(left)}", file=sys.stderr)
    return clean


def remove_manual_proxy(container: str | None, label: str):
    try:
        # An interrupted create can leave a container without returning its ID. Names can predate us.
        if not container:
            container = docker(
                "ps", "-aq", "--no-trunc", "--filter", f"label={label}", timeout=CLEANUP_SECONDS
            ).strip()
        if container:
            _ = docker("rm", "-f", container, timeout=CLEANUP_SECONDS)
    except KeyboardInterrupt:
        message = "manual proxy cleanup interrupted"
        raise DockerError(message) from None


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
            settings = harness_variables(models.providers, access.url, access.token)
            print("  " + " ".join(f"-e {key}={value}" for key, value in settings.items()), file=sys.stderr)
            print("Ctrl-C stops the proxy.", file=sys.stderr, flush=True)
            return subprocess.run(["docker", "logs", "-f", container], check=False).returncode
        finally:
            remove_manual_proxy(container, label)
