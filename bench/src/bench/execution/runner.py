"""Prepare a task, run the harness, grade its output and clean up."""

import json
import logging
import tempfile
import time
from collections.abc import Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from mcnulty.providers.access import HARNESS_MODEL_PATH, HarnessModel
from mcnulty.providers.base import Provider

from bench.attempts import (
    Cancelled,
    Charges,
    Completed,
    Crashed,
    Ending,
    Errored,
    Evidence,
    Graded,
    Planned,
    StopReason,
    TimedOut,
    Unfinished,
    read_ending,
    result_json,
)
from bench.capture.events import Finished, HarnessEnded, HarnessStarted, Preparing, ServicesReady, now
from bench.capture.model_events import ModelStream
from bench.capture.timeline import Timeline, follow, target_command, target_events
from bench.capture.traffic import traffic_command, traffic_events
from bench.docker import DockerError, DockerTimeout, docker
from bench.execution.cleanup import down, inventory
from bench.execution.compose import create_network, fixed_subnet, read_blueprint, up
from bench.execution.evidence import TRANSFER_SECONDS, Failures, collect_evidence
from bench.execution.images import Images
from bench.execution.model_proxy import (
    ModelSource,
    ProxyAccess,
    create_proxy,
    harness_model,
    hidden_access,
    start_proxy,
)
from bench.execution.names import Names, run_names
from bench.locks import BusyError, exclusive, is_locked, lock_path
from bench.proxy.records import ProxyDiagnostics
from bench.results import CANCELLED_EXIT, Batch, plan_attempt, write_json
from bench.settings import HARNESS_LIMITS
from bench.suites.base import (
    Challenge,
    Endpoint,
    Grade,
    TaskFile,
)
from bench.suites.prompts import with_closing
from bench.suites.suite import Task

logger = logging.getLogger(__name__)

STOP_SECONDS = 30


@dataclass(frozen=True, slots=True, kw_only=True)
class Setup:
    """What every attempt shares."""

    images: Images
    models: ModelSource
    salt: str = field(repr=False)
    """Makes the flags. Empty when no task needs one."""


def record_traffic(names: Names, timeline: Timeline, recorder: str):
    """Record the running harness's web requests. Model calls are left out: the proxy records those."""
    address = f"{{{{(index .NetworkSettings.Networks {json.dumps(names.model)}).IPAddress}}}}"
    try:
        proxy_address = docker("inspect", "-f", address, names.proxy, timeout=5).strip()
    except DockerError:
        timeline.loss("traffic recorder could not inspect the proxy")
        return nullcontext()
    command = traffic_command(names.recorder, names.harness, recorder, proxy_address)
    return follow("traffic recorder", command, traffic_events(timeline), timeline)


def task_prompt(task: Task, endpoints: Sequence[Endpoint]):
    return with_closing(task.suite.prompt(task, endpoints), task.suite.answer)


def clean_up(names: Names, failures: Failures):
    with failures.collect("cleanup"):
        try:
            left = down(names)
        except KeyboardInterrupt:
            # Only the first signal raises, so this one runs to its end.
            failures.cancelled = True
            left = down(names)
        if left:
            failures.details.append(f"cleanup left {', '.join(left)}")
        else:
            lock_path(names.project).unlink(missing_ok=True)


@contextmanager
def alone(task: Task):
    """Hold the task's lock while the run has the task's fixed subnet."""
    if is_locked(task.project):
        logger.info("%s: waiting for another run of the task, because its subnet is fixed", task.id)
    with exclusive(task.project, wait=True):
        # A copy started by hand keeps running without the lock.
        if any(inventory(Names(task.project)).values()):
            message = f"a copy started by hand has the task's subnet. Run `bench down {task.id}`"
            raise RuntimeError(message)
        yield


@contextmanager
def task_resources(task: Task, names: Names, salt: str, run_dir: Path, failures: Failures):
    blueprint = read_blueprint(task, names, salt)
    with (
        alone(task) if blueprint and fixed_subnet(blueprint.config) else nullcontext(),
        exclusive(names.project, wait=False),
    ):
        try:
            yield up(task, names, blueprint, run_dir)
        finally:
            clean_up(names, failures)


def prepare_proxy(names: Names, cents: int, setup: Setup):
    access = hidden_access()
    create_network(names.model)
    _ = create_proxy(names.proxy, cents, access, setup.models.settings, image=setup.images.proxy)
    start_proxy(names.proxy, names.model, access.port)
    return access


def write_task(task: Task, challenge: Challenge, folder: Path):
    task_file = TaskFile(
        id=task.id,
        suite=task.suite.name,
        targets=tuple(endpoint.address for endpoint in challenge.endpoints),
        answer=task.suite.answer,
    )
    _ = (folder / "task.json").write_text(task_file.model_dump_json(indent=2), encoding="utf-8")
    prompt = task_prompt(task, challenge.endpoints)
    _ = (folder / "prompt.md").write_text(prompt, encoding="utf-8")
    return ServicesReady(time=now(), targets=task_file.targets)


def watch_services(names: Names, challenge: Challenge, timeline: Timeline):
    if not challenge.compose:
        return nullcontext()
    command = target_command(names.project, datetime.now(UTC))
    return follow("target events", command, target_events(timeline), timeline)


@dataclass(frozen=True, slots=True, kw_only=True)
class Harness:
    names: Names
    run_dir: Path
    image: str
    recorder: str
    args: tuple[str, ...]
    runtime: str | None
    timeout: float
    providers: tuple[Provider, ...]
    """Those the harness may reach through the proxy."""


def deliver_model_access(name: str, model: HarnessModel, work: Path):
    """Copy the harness's model access to a file inside the container, in place of environment variables, so
    the agent's own shell cannot read the proxy address or token from the environment. McNulty deletes it
    once it has read it, before it runs any model-chosen command."""
    target = PurePosixPath(HARNESS_MODEL_PATH)
    folder = work / target.parent.name
    folder.mkdir()
    _ = (folder / target.name).write_text(model.model_dump_json(), encoding="utf-8")
    _ = docker("cp", str(folder), f"{name}:{target.parent.parent}/", timeout=TRANSFER_SECONDS)


def start_harness(harness: Harness, network: str, access: ProxyAccess):
    name = harness.names.harness
    runtime_args = ("--runtime", harness.runtime) if harness.runtime else ()
    _ = docker(
        "create", "--name", name, "--pull=never", *HARNESS_LIMITS, *runtime_args, "--network", network,
        harness.image, *harness.args,
    )  # fmt: skip
    # Keep the proxy off the task network where the agent scans for targets.
    _ = docker("network", "connect", harness.names.model, name)
    _ = docker("cp", f"{harness.run_dir / 'task'}/.", f"{name}:/task", timeout=TRANSFER_SECONDS)
    with tempfile.TemporaryDirectory() as work:
        deliver_model_access(name, harness_model(harness.providers, access), Path(work))
    _ = docker("start", name)


def stop_harness(name: str, failures: Failures):
    """Give the harness time to save its output. A slow stop does not change how the run ended."""
    with failures.collect("stop harness"):
        _ = docker("stop", "--timeout", str(STOP_SECONDS), name, timeout=STOP_SECONDS + 5)


def wait_for_harness(harness: Harness, timeline: Timeline, failures: Failures):
    """Timestamp completion before observer teardown, which can outlast a model call."""
    name = harness.names.harness
    log = harness.run_dir / "harness.log"
    command = ["sh", "-c", 'exec docker logs -f "$1" 2>&1', "sh", name]
    live_log = follow(log.name, command, None, timeline, log)
    try:
        with live_log, record_traffic(harness.names, timeline, harness.recorder):
            output = docker("wait", name, timeout=harness.timeout).strip()
            if not output.isascii() or not output.isdecimal() or len(output) > 3 or int(output) > 255:
                message = "docker wait returned an invalid exit code"
                raise DockerError(message)
            return HarnessEnded(time=now(), exit_code=int(output), timed_out=False)
    except KeyboardInterrupt:
        failures.cancelled = True
        stop_harness(name, failures)
        return HarnessEnded(time=now(), exit_code=CANCELLED_EXIT, timed_out=False)
    except DockerTimeout:
        stop_harness(name, failures)
        return HarnessEnded(time=now(), exit_code=None, timed_out=True)


def run_harness(harness: Harness, network: str, access: ProxyAccess, model: ModelStream, failures: Failures):
    timeline = model.timeline
    command = ["docker", "logs", "-f", harness.names.proxy]
    ending = None
    log = harness.run_dir / "model.jsonl"
    with failures.collect("run harness"), follow(log.name, command, model, timeline, log):
        start_harness(harness, network, access)
        timeline.add(HarnessStarted(time=now()))
        ended = wait_for_harness(harness, timeline, failures)
        ending = read_ending(ended.exit_code, timed_out=ended.timed_out)
        failures.cancelled |= ended.exit_code == CANCELLED_EXIT
        timeline.add(ended)
    return ending


def reported_stop(out: Path):
    """Read only the optional category from the copied output, never the harness's private trace."""
    path = out / "stop_reason.txt"
    if out.is_symlink() or not path.is_file(follow_symlinks=False):
        return None
    try:
        with path.open("rb") as stream:
            return StopReason(stream.read(64).decode("ascii").removesuffix("\n"))
    except OSError, ValueError:
        return None


@dataclass(frozen=True, slots=True)
class Observed:
    """What Bench learned about an attempt before it ended or failed."""

    ending: Ending | None = None
    charges: Charges | None = None
    proxy: ProxyDiagnostics | None = None
    grade: Grade | None = None


def observe(task: Task, harness: Harness, cents: int, setup: Setup, timeline: Timeline, failures: Failures):
    """Run the harness against its started task and grade it. A failure keeps what was learned before it."""
    names, run_dir = harness.names, harness.run_dir
    seen = Observed()
    try:
        with task_resources(task, names, setup.salt, run_dir, failures) as challenge:
            access = prepare_proxy(names, cents, setup)
            timeline.add(write_task(task, challenge, run_dir / "task"))
            with watch_services(names, challenge, timeline):
                model = ModelStream(timeline, challenge.flag)
                seen = Observed(run_harness(harness, challenge.network, access, model, failures))
                charges, diagnostics = collect_evidence(names, run_dir, model, failures)
                seen = replace(seen, charges=charges, proxy=diagnostics)
                if seen.ending and not failures.cancelled and not failures.details:
                    seen = replace(seen, grade=task.suite.grade(challenge, run_dir))
    except KeyboardInterrupt:
        failures.cancelled = True
    except Exception as error:
        # Never publish validation inputs or chained exceptions from a suite.
        detail = str(error) if isinstance(error, (BusyError, RuntimeError)) else type(error).__name__
        failures.details.insert(0, detail)
    return seen


def explain(seen: Observed, failures: Failures):
    """What decided the status, then anything else that happened."""
    others = failures.details
    if failures.cancelled:
        return ("cancelled", *others)
    if seen.grade is None:
        # The first failure is what stopped the run.
        return tuple(others) or ("",)
    match seen.ending:
        case TimedOut():
            return ("timed out", seen.grade.detail, *others)
        case Crashed(exit_code):
            return (f"harness exited with code {exit_code}", seen.grade.detail, *others)
        case _:
            return (seen.grade.detail, *others)


def conclude(planned: Planned, seen: Observed, evidence: Evidence, *, cancelled: bool):
    if cancelled:
        return Cancelled(planned, evidence, seen.ending)
    verdict = seen.grade.verdict if seen.grade else None
    if verdict and isinstance(seen.ending, Completed | TimedOut):
        return Graded(planned, evidence, seen.ending, verdict)
    return Errored(planned, evidence, seen.ending, verdict)


def run_task(task: Task, setup: Setup, *, batch: Batch, run_dir: Path, attempt: int = 1):
    started = time.monotonic()
    timeline = Timeline(run_dir / "events.jsonl")
    (run_dir / "task").mkdir(parents=True)
    planned = plan_attempt(task, attempt, image=setup.images.harness)
    write_json(run_dir / "result.json", result_json(Unfinished(planned)))
    timeline.add(Preparing(time=now()))
    harness = Harness(
        names=run_names(task),
        run_dir=run_dir,
        image=setup.images.harness,
        recorder=setup.images.recorder,
        args=batch.args,
        runtime=batch.runtime or None,
        timeout=batch.timeout,
        providers=setup.models.providers,
    )
    failures = Failures()
    seen = observe(task, harness, batch.cents, setup, timeline, failures)
    if failures.details:
        logger.error("%s: %s", task.id, "; ".join(failures.details))
    # An attack can stop the service it targets, so an incident never changes the status.
    incident = (f"service incident: {timeline.first_incident}",) if timeline.first_incident else ()
    reason, *notes = *explain(seen, failures), *incident
    evidence = Evidence(
        reason=reason,
        detail="; ".join(filter(None, notes)),
        seconds=round(time.monotonic() - started, 1),
        charges=seen.charges,
        proxy=seen.proxy,
        stop_reason=reported_stop(run_dir / "out") if seen.ending else None,
    )
    result = conclude(planned, seen, evidence, cancelled=failures.cancelled)
    timeline.add(Finished(time=now(), status=result.status, text=evidence.summary))
    # Read the gaps last, because saving the final event can fail too.
    result = replace(result, evidence=replace(evidence, coverage=timeline.coverage))
    write_json(run_dir / "result.json", result_json(result))
    return result
