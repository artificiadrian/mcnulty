import os
import select
import shutil
import signal
import subprocess
from contextlib import contextmanager, suppress
from importlib.resources import files
from pathlib import Path
from time import monotonic

from mcnulty.interpreter.kernel import HEADER, OUTPUT_BYTES, decode_header, encode_request, transcript_path
from mcnulty.interpreter.tool import Execution, Script

# The kernel stops a call itself. This much later the controller gives up on it.
GRACE_SECONDS = 30
# The kernel runs on the first python3 on PATH, which in the image is the machine's own Python and not the
# controller's environment, so it imports what the model installs. Its source travels as an argument.
KERNEL = files("mcnulty.interpreter").joinpath("kernel.py").read_text(encoding="utf-8")


class SessionError(RuntimeError):
    """The interpreter stopped responding. Its namespace cannot be recovered."""


def read_exactly(descriptor: int, size: int, deadline: float):
    data = bytearray()
    while len(data) < size:
        ready, _, _ = select.select([descriptor], [], [], max(0, deadline - monotonic()))
        if not ready:
            message = "Python interpreter did not stop the call"
            raise SessionError(message)
        chunk = os.read(descriptor, size - len(data))
        if not chunk:
            message = "Python interpreter exited during execution"
            raise SessionError(message)
        data.extend(chunk)
    return bytes(data)


@contextmanager
def session(workspace: Path):
    """Start a fresh interpreter in `workspace` and yield a function that runs one script in it."""
    workspace.mkdir(parents=True, exist_ok=True)
    python = shutil.which("python3")
    if python is None:
        message = "No python3 on PATH to run model code"
        raise SessionError(message)
    process = subprocess.Popen(  # noqa: S603 - the machine's python3 and the kernel's own source.
        [python, "-u", "-c", KERNEL],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        cwd=workspace,
        start_new_session=True,
    )
    requests, output = process.stdin, process.stdout
    if requests is None or output is None:
        process.kill()
        message = "Python interpreter started without pipes"
        raise SessionError(message)
    replies = output.fileno()
    calls = 0

    def run_python(script: Script):
        nonlocal calls
        calls += 1
        try:
            _ = requests.write(encode_request(script.seconds, script.code))
            requests.flush()
        except BrokenPipeError as error:
            message = "Python interpreter exited during execution"
            raise SessionError(message) from error
        deadline = monotonic() + script.seconds + GRACE_SECONDS
        header = read_exactly(replies, HEADER.size, deadline)
        try:
            status, size, state_size = decode_header(header)
        except ValueError as error:
            raise SessionError(str(error)) from error
        data = read_exactly(replies, size, deadline)
        state = read_exactly(replies, state_size, deadline).decode(errors="replace") if state_size else ""
        truncated = size > OUTPUT_BYTES
        full = transcript_path(workspace, calls).resolve() if truncated else None
        return Execution(data[:OUTPUT_BYTES].decode(errors="replace"), status, truncated, full, state)

    try:
        yield run_python
    finally:
        # Stop the interpreter and whatever it started, such as a browser. macOS refuses to signal a
        # group whose leader has exited but is not yet reaped.
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        _ = process.wait()
        requests.close()
        output.close()
