"""Saves what a finished run left: the harness's output and log, and the proxy's verified record."""

import errno
import os
import subprocess
import tarfile
import threading
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from bench.capture.events import GapKind
from bench.capture.model_events import ModelStream
from bench.contract import OUT_FOLDER, REPORT
from bench.docker import DockerError, run_docker
from bench.execution.model_proxy import stop_proxy
from bench.execution.names import Names
from bench.proxy.ledger import ledger
from bench.proxy.records import ROW, read_diagnostics
from bench.saved.attempts import Charges

TRANSFER_SECONDS = 120
OUTPUT_BYTES = 1024**3
"""The most harness output copied. Each file counts its declared size, so a sparse file counts in full."""


def fetch_log(name: str, final: Path, *, merge: bool):
    """Save a container's log. Returns what it wrote to stderr, which `merge` puts into the log."""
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
    return result.stderr or ""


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

    def link(member: tarfile.TarInfo):
        """For a hard link it cannot make, tarfile would read the rest of the stream to copy the file instead.
        A link to a skipped file is skipped too."""
        safe = kept(member, str(destination))
        if safe and (destination / safe.linkname).exists():
            os.link((destination / safe.linkname).resolve(), destination / safe.name)

    try:
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for member in archive:
                try:
                    if member.islnk():
                        link(member)
                    else:
                        archive.extract(member, destination, filter=kept)
                except OSError as error:
                    if error.errno in (errno.ENOSPC, errno.EDQUOT):
                        raise
                    unwritable += 1
    except OverBudget:
        return Extracted(complete=False, unwritable=unwritable)
    return Extracted(complete=True, unwritable=unwritable)


def copy_folder(name: str, source: str, destination: Path):
    """Copy a file or folder out of a container. A plain `docker cp` writes sparse files in full and fails on
    device nodes, so the tar it streams is extracted here instead."""
    reader, writer = os.pipe()
    outcome: list[Extracted | OSError | tarfile.TarError] = []

    def extract():
        # Closing the reader early ends docker with a broken pipe.
        with os.fdopen(reader, "rb") as stream:
            try:
                outcome.append(extract_output(stream, destination))
            except (OSError, tarfile.TarError) as error:
                outcome.append(error)

    thread = threading.Thread(target=extract)
    thread.start()
    try:
        result = run_docker("cp", f"{name}:{source}", "-", stdout=writer, timeout=TRANSFER_SECONDS)
    finally:
        os.close(writer)
        thread.join()
    [extracted] = outcome
    if isinstance(extracted, Extracted) and not extracted.complete:
        return extracted
    if result.returncode:
        message = f"docker cp failed with exit code {result.returncode}"
        raise DockerError(message)
    if not isinstance(extracted, Extracted):
        message = f"harness output could not be extracted: {extracted}"
        raise DockerError(message)
    return extracted


def copy_output(name: str, run_dir: Path, model: ModelStream):
    """Copy the harness's /out to `run_dir/out`."""
    extracted = copy_folder(name, OUT_FOLDER, run_dir)
    if extracted.unwritable:
        detail = f"{extracted.unwritable} files of harness output could not be written here"
        model.timeline.gap(GapKind.OUTPUT, detail)
    if extracted.complete:
        return
    model.timeline.gap(GapKind.OUTPUT, f"harness output over {OUTPUT_BYTES} bytes; the rest was not copied")
    report = run_dir / OUT_FOLDER.strip("/") / REPORT
    if not report.exists():
        # Large files can come first. The report decides the grade, so it is fetched on its own.
        with suppress(DockerError, OSError):
            report.parent.mkdir(parents=True, exist_ok=True)
            _ = copy_folder(name, f"{OUT_FOLDER}/{REPORT}", report.parent)


def collect_evidence(names: Names, run_dir: Path, model: ModelStream, failures: Failures):
    charges = None
    diagnostics = None
    name = names.harness
    with failures.collect("save harness log"):
        _ = fetch_log(name, run_dir / "harness.log", merge=True)
    with failures.collect("copy harness output"):
        copy_output(name, run_dir, model)
    drained = False
    with failures.collect("drain proxy"):
        stop_proxy(names.proxy)
        drained = True
    with failures.collect("save proxy log"):
        # The live log stays in place until the final one is checked.
        live, final = run_dir / "model.jsonl", run_dir / "model.final.jsonl"
        stderr = fetch_log(names.proxy, final, merge=False)
        diagnostics = read_diagnostics(stderr)
        verified = save_proxy_log(final, live, model)
        if drained:
            charges = verified
    if charges is None:
        model.timeline.gap(GapKind.MODEL, "model.jsonl final record unavailable")
    return charges, diagnostics
