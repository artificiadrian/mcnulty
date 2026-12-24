import os
import subprocess
from collections.abc import Mapping
from typing import BinaryIO

from mcnulty.providers.registry import PROVIDERS

PROVIDER_VARIABLES = tuple(
    name for provider in PROVIDERS.values() for name in (provider.key_variable, provider.url_variable)
)


def child_environment():
    env = os.environ.copy()
    for name in PROVIDER_VARIABLES:
        env.pop(name, None)
    return env


class DockerError(RuntimeError):
    """Only the operation and status may leave this boundary. Even stderr can contain secrets."""


class DockerTimeout(DockerError):
    pass


def run_docker(
    *args: str,
    timeout: float | None,
    env: Mapping[str, str] | None = None,
    stdout: BinaryIO | int = subprocess.PIPE,
    stderr: int = subprocess.PIPE,
):
    """Keep Docker clients outside the terminal's foreground process group during cleanup."""
    return subprocess.run(
        ["docker", *args],
        env=child_environment() if env is None else env,
        timeout=timeout,
        stdout=stdout,
        stderr=stderr,
        text=True,
        errors="replace" if args[0] == "logs" else "strict",
        check=False,
        start_new_session=True,
    )


def docker(*args: str, env: Mapping[str, str] | None = None, timeout: float | None = 30):
    operation = args[0]
    if operation == "compose":
        action = next(arg for arg in args if arg in {"build", "config", "up", "ps", "exec"})
        operation = f"compose {action}"
    elif operation in {"network", "image", "volume"}:
        operation = f"{operation} {args[1]}"
    try:
        result = run_docker(*args, env=env, timeout=timeout)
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
