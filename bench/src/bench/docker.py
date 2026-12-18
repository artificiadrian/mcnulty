import os
import subprocess

from catalog import PROVIDERS


def child_environment():
    env = os.environ.copy()
    for provider in PROVIDERS.values():
        env.pop(provider.key_variable, None)
        env.pop(provider.url_variable, None)
    return env


class DockerError(RuntimeError):
    """Only the operation and status may leave this boundary. Even stderr can contain secrets."""


class DockerTimeout(DockerError):
    pass


def docker(*args: str, env: dict[str, str] | None = None, timeout: float | None = None):
    operation = args[0]
    if operation == "compose":
        action = next(arg for arg in args if arg in {"build", "config", "up", "ps", "exec"})
        operation = f"compose {action}"
    elif operation in {"network", "image", "volume"}:
        operation = f"{operation} {args[1]}"
    try:
        # Keep cleanup commands out of the terminal's foreground process group.
        result = subprocess.run(
            ["docker", *args],
            env=child_environment() if env is None else env,
            timeout=timeout,
            capture_output=True,
            text=True,
            check=False,
            start_new_session=True,
        )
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
