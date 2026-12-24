"""Challenges and proxies started by hand, to work on a task or a harness without a batch."""

import secrets
import subprocess
import sys
from pathlib import Path

from bench.execution.resources import (
    ModelSource,
    ProxyAccess,
    build_proxy,
    create_proxy,
    down,
    proxy_settings,
    remove_manual_proxy,
    start_clean,
    start_proxy,
    up,
)
from bench.execution.runner import task_prompt
from bench.locks import BusyError, exclusive
from bench.proxy.config import MANUAL_PORT
from bench.suites.suite import Task


def start_by_hand(task: Task, runs: Path, salt: str):
    if task.suite.services is None:
        sys.exit(f"{task.id} has no services to start. Use `bench run`.")
    work_dir = runs / "up" / task.id
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive(task.project, wait=False):
            start_clean(task)
            try:
                challenge = up(task, salt, work_dir)
                prompt = task_prompt(task, challenge.endpoints)
                _ = (work_dir / "prompt.md").write_text(prompt, encoding="utf-8")
            except BaseException:
                if left := down(task):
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


def remove(tasks: list[Task]):
    """Remove what the tasks' runs left. Returns whether everything is gone."""
    clean = True
    for task in tasks:
        try:
            with exclusive(task.project, wait=False):
                left = down(task)
        except BusyError as error:
            left = [str(error)]
        if left:
            clean = False
            print(f"{task.id}: could not remove {', '.join(left)}", file=sys.stderr)
    return clean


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
            settings = proxy_settings(models.providers, access)
            print("  " + " ".join(f"-e {key}={value}" for key, value in settings.items()), file=sys.stderr)
            print("Ctrl-C stops the proxy.", file=sys.stderr, flush=True)
            return subprocess.run(["docker", "logs", "-f", container], check=False).returncode
        finally:
            remove_manual_proxy(container, label)
