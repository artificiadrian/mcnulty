import subprocess


class DockerError(Exception):
    def __init__(self, args: tuple[str, ...], output: str):
        super().__init__(f"docker {' '.join(args)} failed:\n{output.strip()[-4000:]}")


def docker(*args: str, env: dict[str, str] | None = None, timeout: float | None = None):
    """Run a docker command and return its stdout; raise DockerError with its output on failure.

    The command runs in its own session, so a Ctrl-C in the terminal reaches only Bench, which
    decides what to stop. Otherwise a repeated Ctrl-C kills the commands that clean up the run.
    """
    result = subprocess.run(
        ["docker", *args],
        env=env,
        timeout=timeout,
        capture_output=True,
        text=True,
        check=False,
        start_new_session=True,
    )
    if result.returncode != 0:
        raise DockerError(args, result.stdout + result.stderr)
    return result.stdout
