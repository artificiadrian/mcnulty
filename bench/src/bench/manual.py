"""Challenges and proxies started by hand, to work on a task or a harness without a batch."""

import secrets
import subprocess
import sys
from pathlib import Path

from bench.checkouts import restore
from bench.execution.resources import (
    ModelSource,
    Names,
    ProxyAccess,
    build_proxy,
    create_proxy,
    down,
    proxy_settings,
    read_blueprint,
    remove_manual_proxy,
    run_projects,
    start_clean,
    start_proxy,
    up,
)
from bench.execution.runner import task_prompt
from bench.locks import BusyError, exclusive
from bench.proxy.config import MANUAL_PORT
from bench.suites.suite import Checkout, Task


def start_by_hand(task: Task, runs: Path, salt: str):
    if task.suite.services is None:
        sys.exit(f"{task.id} has no services to start. Use `bench run`.")
    work_dir = runs / "up" / task.id
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive(task.project, wait=False):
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
    """Remove the copies of the tasks started by hand and what killed runs left. Returns whether everything
    is gone."""
    clean = True
    try:
        runs = run_projects()
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return False
    for project, task in {task.project: task for task in tasks}.items():
        copies = [Names(project), *(run for run in runs if run.project.startswith(f"{project}-run-"))]
        left = [item for names in copies for item in remove_copy(names)]
        source = task.suite.source
        if not left and isinstance(source, Checkout):
            try:
                left = [
                    str(path) for path in restore(task.suite.name, task.root, [task.folder], source.fixes)
                ]
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                left = [f"changes in the checkout: {error}"]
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
