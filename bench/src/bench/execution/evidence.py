import os
import subprocess
import tarfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from bench.attempts import Charges
from bench.capture.model_events import ModelStream
from bench.docker import DockerError, docker, run_docker
from bench.execution.resources import harness_name, proxy_name
from bench.proxy import config as proxy
from bench.proxy.records import read_diagnostics
from bench.results import ledger
from bench.suites.suite import Task

TRANSFER_SECONDS = 120
OUTPUT_BYTES = 1024**3
"""The most harness output copied. Each file counts its declared size, so a sparse file counts in full."""


def fetch_log(name: str, live: Path, *, include_stderr: bool):
    """Keep the live log in place until the final read succeeds."""
    final = live.with_suffix(f".final{live.suffix}")
    with final.open("wb") as file:
        result = run_docker(
            "logs",
            name,
            timeout=TRANSFER_SECONDS,
            stdout=file,
            stderr=subprocess.STDOUT if include_stderr else subprocess.PIPE,
        )
    if result.returncode:
        message = f"docker logs failed with exit code {result.returncode} for {final.name}"
        raise DockerError(message)
    return final, read_diagnostics(result.stderr or "") if not include_stderr else None


def verify_prefix(live: Path, final: Path):
    if live.exists():
        # Compare as text because the live reader normalizes newlines and replaces invalid UTF-8.
        with live.open(encoding="utf-8") as before, final.open(encoding="utf-8", errors="replace") as after:
            while chunk := before.read(65536):
                if after.read(len(chunk)) != chunk:
                    message = f"{final.name} does not contain the live log"
                    raise RuntimeError(message)


def save_proxy_log(final: Path, live: Path, model: ModelStream):
    """Save the proxy's request log and return its verified charges."""
    verify_prefix(live, final)
    try:
        with final.open(encoding="utf-8") as lines:
            verified = ledger(lines, projected=model.cursor)
    except ValueError as error:
        message = f"could not validate spending in {final.name}"
        raise RuntimeError(message) from error
    if verified.count > verified.projected:
        with final.open(encoding="utf-8") as lines:
            model.replay(verified.suffix(lines))
    if verified.usd is None:
        message = f"unknown cost in {final.name}"
        raise RuntimeError(message)
    _ = final.replace(live)
    return Charges(verified.usd, verified.lost_usd)


@dataclass(slots=True)
class Failures:
    """Collect independent failures without allowing a later one to mask cancellation."""

    cancelled: bool = False
    details: list[str] = field(default_factory=list)

    @contextmanager
    def collect(self, operation: str):
        try:
            yield
        except KeyboardInterrupt:
            self.cancelled = True
            self.details.append(f"{operation} interrupted")
        except subprocess.TimeoutExpired:
            self.details.append(f"{operation} timed out")
        except Exception as error:
            message = f"{operation}: {error}" if isinstance(error, RuntimeError) else f"{operation} failed"
            self.details.append(message)


class OverBudget(Exception):
    pass


def extract_output(stream: IO[bytes], destination: Path):
    """Extract a tar stream of harness output. Skips device nodes, FIFOs, absolute paths and links that leave
    `destination`, which a model can create, and stops at OUTPUT_BYTES. Returns whether everything fit."""
    copied = 0

    def kept(member: tarfile.TarInfo, path: str):
        nonlocal copied
        try:
            safe = tarfile.data_filter(member, path)
        except tarfile.FilterError:
            return None
        copied += safe.size
        if copied > OUTPUT_BYTES:
            raise OverBudget
        return safe

    try:
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            archive.extractall(destination, filter=kept)  # noqa: S202 - `kept` applies the data filter.
    except OverBudget:
        return False
    return True


def copy_output(name: str, run_dir: Path, model: ModelStream):
    """Copy the harness's /out to `run_dir/out`. A plain `docker cp` writes sparse files in full and fails on
    device nodes, so the tar it streams is extracted here instead."""
    reader, writer = os.pipe()
    outcome: list[bool | BaseException] = []

    def extract():
        # Closing the reader early ends docker with a broken pipe.
        with os.fdopen(reader, "rb") as stream:
            try:
                outcome.append(extract_output(stream, run_dir))
            except (OSError, tarfile.TarError) as error:
                outcome.append(error)

    thread = threading.Thread(target=extract)
    thread.start()
    try:
        result = run_docker("cp", f"{name}:/out", "-", stdout=writer, timeout=TRANSFER_SECONDS)
    finally:
        os.close(writer)
        thread.join()
    [complete] = outcome
    if complete is False:
        model.timeline.loss(f"harness output over {OUTPUT_BYTES} bytes; the rest was not copied")
        return
    if result.returncode:
        message = f"docker cp failed with exit code {result.returncode}"
        raise DockerError(message)
    if isinstance(complete, BaseException):
        message = f"harness output could not be extracted: {complete}"
        raise DockerError(message)


def collect_evidence(task: Task, run_dir: Path, model: ModelStream, failures: Failures):
    charges = None
    diagnostics = None
    name = harness_name(task)
    live = run_dir / "harness.log"
    with failures.collect("save harness log"):
        final, _ = fetch_log(name, live, include_stderr=True)
        verify_prefix(live, final)
        _ = final.replace(live)
    with failures.collect("copy harness output"):
        copy_output(name, run_dir, model)
    drained = False
    with failures.collect("drain proxy"):
        grace = proxy.DRAIN_SECONDS + 2
        _ = docker("stop", "--timeout", str(grace), proxy_name(task), timeout=grace + 5)
        drained = True
    with failures.collect("save proxy log"):
        live = run_dir / "model.jsonl"
        final, diagnostics = fetch_log(proxy_name(task), live, include_stderr=False)
        verified = save_proxy_log(final, live, model)
        if drained:
            charges = verified
    if charges is None:
        model.timeline.loss("model.jsonl final record unavailable")
    return charges, diagnostics
