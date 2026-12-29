"""Runs the Docker command line and turns its failures into errors."""

import os
import subprocess
from collections.abc import Mapping
from typing import BinaryIO

CLEANUP_SECONDS = 30
OLDEST_ENGINE = 28
NO_VARIABLES: Mapping[str, str] = frozendict()


class DockerError(RuntimeError):
    """Only the operation and status may leave this boundary. Even stderr can contain secrets."""


class DockerTimeout(DockerError):
    pass


def run_docker(
    *args: str,
    timeout: float | None,
    env: Mapping[str, str] = NO_VARIABLES,
    stdout: BinaryIO | int = subprocess.PIPE,
    stderr: int = subprocess.PIPE,
    stdin: BinaryIO | None = None,
):
    """Keep Docker clients outside the terminal's foreground process group during cleanup. `env` adds to
    Bench's own environment, from which `main` has already taken the provider keys."""
    return subprocess.run(
        ["docker", *args],
        env=os.environ | env,
        timeout=timeout,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        text=True,
        errors="replace" if args[0] == "logs" else "strict",
        check=False,
        start_new_session=True,
    )


def docker(
    *args: str,
    env: Mapping[str, str] = NO_VARIABLES,
    timeout: float | None = 30,
    stdin: BinaryIO | None = None,
):
    operation = args[0]
    if operation == "compose":
        action = next(arg for arg in args if arg in {"build", "config", "up", "ps", "exec"})
        operation = f"compose {action}"
    elif operation in {"network", "image", "volume"}:
        operation = f"{operation} {args[1]}"
    try:
        result = run_docker(*args, env=env, timeout=timeout, stdin=stdin)
    except subprocess.TimeoutExpired:
        message = f"docker {operation} timed out"
        raise DockerTimeout(message) from None
    except OSError, ValueError, subprocess.SubprocessError:
        message = f"docker {operation} failed"
        raise DockerError(message) from None
    if result.returncode:
        message = f"docker {operation} failed with exit code {result.returncode}"
        raise DockerError(message)
    return result.stdout


def check_engine():
    """Older engines ignore the option that keeps task networks away from this machine."""
    try:
        version = docker("version", "--format", "{{.Server.Version}}").strip()
    except DockerError:
        message = "Docker does not answer. Start it and try again"
        raise DockerError(message) from None
    major = version.partition(".")[0]
    if not major.isdecimal() or int(major) < OLDEST_ENGINE:
        message = f"Bench needs Docker Engine {OLDEST_ENGINE} or newer. This is {version}."
        raise DockerError(message)


def quiet(*args: str):
    """Run a cleanup command whose failure, such as a missing resource, is checked afterwards.

    Like `docker`, it runs in its own session so a Ctrl-C cannot kill it.
    """
    try:
        _ = run_docker(*args, timeout=CLEANUP_SECONDS, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        message = "docker cleanup timed out"
        raise DockerTimeout(message) from None
