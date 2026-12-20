import subprocess
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from bench.capture.model_events import ModelStream
from bench.docker import DockerError, docker, run_docker
from bench.execution.resources import harness_name, proxy_name
from bench.proxy import config as proxy
from bench.proxy.records import read_diagnostics
from bench.results import ledger
from bench.suites.base import Task

TRANSFER_SECONDS = 120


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
    """Save the proxy's request log and return the run's spending in US dollars."""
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
    final.replace(live)
    return verified.usd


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


def collect_evidence(task: Task, run_dir: Path, model: ModelStream, failures: Failures):
    usd = None
    diagnostics = None
    name = harness_name(task)
    live = run_dir / "harness.log"
    with failures.collect("save harness log"):
        final, _ = fetch_log(name, live, include_stderr=True)
        verify_prefix(live, final)
        final.replace(live)
    with failures.collect("copy harness output"):
        docker("cp", f"{name}:/out/.", str(run_dir / "out"), timeout=TRANSFER_SECONDS)
    drained = False
    with failures.collect("drain proxy"):
        grace = proxy.DRAIN_SECONDS + 2
        docker("stop", "--timeout", str(grace), proxy_name(task), timeout=grace + 5)
        drained = True
    with failures.collect("save proxy log"):
        live = run_dir / "model.jsonl"
        final, diagnostics = fetch_log(proxy_name(task), live, include_stderr=False)
        charge = save_proxy_log(final, live, model)
        if drained:
            usd = charge
    if usd is None:
        model.timeline.loss("model.jsonl final record unavailable")
    return usd, diagnostics
