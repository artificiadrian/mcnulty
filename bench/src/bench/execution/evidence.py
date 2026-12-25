import errno
import os
import subprocess
import tarfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from bench.capture.model_events import ModelStream
from bench.contract import OUT_FOLDER
from bench.docker import DockerError, run_docker
from bench.execution.model_proxy import stop_proxy
from bench.execution.names import Names
from bench.proxy.ledger import ledger
from bench.proxy.records import ROW, read_diagnostics
from bench.saved.attempts import Charges

TRANSFER_SECONDS = 120
OUTPUT_BYTES = 1024**3
"""The most harness output copied. Each file counts its declared size, so a sparse file counts in full."""


def fetch_log(name: str, live: Path, *, merge: bool):
    """Keep the live log in place until the final read succeeds. Returns the final log and what the container
    wrote to stderr, which `merge` puts into the log."""
    final = live.with_suffix(f".final{live.suffix}")
    with final.open("wb") as file:
        result = run_docker(
            "logs",
            name,
            timeout=TRANSFER_SECONDS,
            stdout=file,
            stderr=subprocess.STDOUT if merge else subprocess.PIPE,
        )
    if result.returncode:
        message = f"docker logs failed with exit code {result.returncode} for {final.name}"
        raise DockerError(message)
    return final, result.stderr or ""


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
            verified = ledger(lines)
    except ValueError as error:
        message = f"could not validate spending in {final.name}"
        raise RuntimeError(message) from error
    if verified.rows > model.lines:
        with final.open(encoding="utf-8") as lines:
            model.complete(map(ROW.validate_json, lines))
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


@dataclass(frozen=True, slots=True)
class Extracted:
    complete: bool
    """Whether everything fit."""
    unwritable: int
    """Files this machine could not hold, such as names that differ only in case on macOS."""


def extract_output(stream: IO[bytes], destination: Path):
    """Extract a tar stream of harness output. Skips device nodes, FIFOs, absolute paths and links that leave
    `destination`, which a model can create, and stops at OUTPUT_BYTES."""
    copied = unwritable = 0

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
            for member in archive:
                # For a link to a skipped file, tarfile would read the rest of the stream to look for it.
                if member.islnk() and not (destination / member.linkname).exists():
                    continue
                try:
                    archive.extract(member, destination, filter=kept)
                except OSError as error:
                    if error.errno in (errno.ENOSPC, errno.EDQUOT):
                        raise
                    unwritable += 1
    except OverBudget:
        return Extracted(complete=False, unwritable=unwritable)
    return Extracted(complete=True, unwritable=unwritable)


def copy_output(name: str, run_dir: Path, model: ModelStream):
    """Copy the harness's /out to `run_dir/out`. A plain `docker cp` writes sparse files in full and fails on
    device nodes, so the tar it streams is extracted here instead."""
    reader, writer = os.pipe()
    outcome: list[Extracted | OSError | tarfile.TarError] = []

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
        result = run_docker("cp", f"{name}:{OUT_FOLDER}", "-", stdout=writer, timeout=TRANSFER_SECONDS)
    finally:
        os.close(writer)
        thread.join()
    [extracted] = outcome
    if isinstance(extracted, Extracted) and extracted.unwritable:
        model.timeline.loss(f"{extracted.unwritable} files of harness output could not be written here")
    if isinstance(extracted, Extracted) and not extracted.complete:
        model.timeline.loss(f"harness output over {OUTPUT_BYTES} bytes; the rest was not copied")
        return
    if result.returncode:
        message = f"docker cp failed with exit code {result.returncode}"
        raise DockerError(message)
    if not isinstance(extracted, Extracted):
        message = f"harness output could not be extracted: {extracted}"
        raise DockerError(message)


def collect_evidence(names: Names, run_dir: Path, model: ModelStream, failures: Failures):
    charges = None
    diagnostics = None
    name = names.harness
    live = run_dir / "harness.log"
    with failures.collect("save harness log"):
        final, _ = fetch_log(name, live, merge=True)
        verify_prefix(live, final)
        _ = final.replace(live)
    with failures.collect("copy harness output"):
        copy_output(name, run_dir, model)
    drained = False
    with failures.collect("drain proxy"):
        stop_proxy(names.proxy)
        drained = True
    with failures.collect("save proxy log"):
        live = run_dir / "model.jsonl"
        final, stderr = fetch_log(names.proxy, live, merge=False)
        diagnostics = read_diagnostics(stderr)
        verified = save_proxy_log(final, live, model)
        if drained:
            charges = verified
    if charges is None:
        model.timeline.loss("model.jsonl final record unavailable")
    return charges, diagnostics
