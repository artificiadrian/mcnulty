"""Run as the controller's child process on the machine's own Python, so it uses only the standard library.

Each request arrives on stdin as one line: the call's time limit in seconds, a space and the base64 code.
Each reply leaves on stdout.
"""

import base64
import os
import signal
import sys
import traceback
from threading import Lock, Thread
from types import FrameType

LENGTH_BYTES = 2
HEADER_BYTES = 1 + LENGTH_BYTES  # Exit status followed by the output length.
OUTPUT_BYTES = 32 * 1024
"""Up to one byte more is sent, to show truncation, so OUTPUT_BYTES + 1 must fit in LENGTH_BYTES."""
LINGER_SECONDS = 1


class CallTimeout(BaseException):
    """A BaseException, so `except Exception` in the model's code does not swallow it."""


def execute(code: str, namespace: dict[str, object]):
    try:
        # A name of its own keeps the kernel's source out of the model's tracebacks.
        exec(compile(code, "<call>", "exec"), namespace)  # noqa: S102 - the machine is the boundary.
    except SystemExit as error:
        if error.code is None:
            return 0
        if isinstance(error.code, int):
            return error.code % 256
        print(error.code, file=sys.stderr)
        return 1
    except CallTimeout as error:
        print(error, file=sys.stderr)
        return 1
    except BaseException as error:
        # Leave out this function's frame, so the model sees only its own code.
        if error.__traceback__ is not None:
            _ = error.with_traceback(error.__traceback__.tb_next)
        traceback.print_exception(error)
        return 1
    return 0


def capture(code: str, namespace: dict[str, object], seconds: int):
    reader, writer = os.pipe()
    output = bytearray()
    lock = Lock()
    returned = False

    def drain():
        # Keep draining after the cap and after the call, so no writer blocks on a full pipe.
        while chunk := os.read(reader, 65536):
            with lock:
                if not returned:
                    output.extend(chunk[: OUTPUT_BYTES + 1 - len(output)])
        os.close(reader)

    def stop(_signum: int, _frame: FrameType | None):
        message = f"The call was stopped after {seconds} seconds. Earlier assignments are kept."
        raise CallTimeout(message)

    thread = Thread(target=drain, daemon=True)
    thread.start()
    # Redirect the descriptors so child processes and native writes are captured too.
    _ = os.dup2(writer, 1)
    _ = os.dup2(writer, 2)
    os.close(writer)
    _ = signal.signal(signal.SIGALRM, stop)
    _ = signal.alarm(seconds)
    try:
        status = execute(code, namespace)
    finally:
        _ = signal.alarm(0)
        _ = os.dup2(0, 1)
        _ = os.dup2(0, 2)
        # A process left running, such as a browser, holds the pipe open, so the end never comes.
        thread.join(LINGER_SECONDS)
        with lock:
            returned = True
            result = bytes(output)
    return bytes([status]) + len(result).to_bytes(LENGTH_BYTES) + result


def main():
    # Keep the protocol on private descriptors, which child processes do not inherit.
    requests = os.fdopen(os.dup(0), "rb")
    replies = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_RDWR)
    for descriptor in (0, 1, 2):
        _ = os.dup2(null, descriptor)
    os.close(null)
    namespace: dict[str, object] = {"__name__": "__main__"}
    with requests, replies:
        for request in requests:
            seconds, code = request.split(b" ", 1)
            _ = replies.write(capture(base64.b64decode(code).decode(), namespace, int(seconds)))
            replies.flush()


if __name__ == "__main__":
    main()
