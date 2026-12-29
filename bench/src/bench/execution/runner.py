"""Prepare a task, run the harness, grade its output and clean up."""

import json
import logging
import tempfile
import time
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from mcnulty.providers.access import HARNESS_MODEL_PATH, HarnessModel

from bench.capture.events import (
    FilesGiven,
    Finished,
    GapKind,
    HarnessEnded,
    HarnessStarted,
    Preparing,
    ServicesReady,
    now,
)
from bench.capture.model_events import ModelStream
from bench.capture.timeline import (
    FLAG_GATEWAY,
    MODEL_LOG,
    PACKAGE_GATEWAY,
    TARGET_EVENTS,
    TRAFFIC_RECORDER,
    Timeline,
    follow,
    gateway_events,
    target_command,
    target_events,
)
from bench.capture.traffic import missed_traffic, traffic_command, traffic_events
from bench.contract import CANCELLED_EXIT, INSTRUCTIONS, STOP_REASON, TASK_FOLDER, StopReason
from bench.docker import DockerError, DockerTimeout, docker
from bench.execution.cleanup import inventory, remove_run
from bench.execution.compose import create_network, fixed_subnet, read_blueprint, up
from bench.execution.evidence import TRANSFER_SECONDS, Failures, collect_evidence
from bench.execution.images import Images
from bench.execution.model_proxy import (
    PROXY_HOST,
    ModelSource,
    ProxyAccess,
    create_proxy,
    harness_model,
    hidden_access,
)
from bench.execution.names import Names, run_names
from bench.execution.package_gateway import GATEWAY_HOST, INSTALLER_VARIABLES, create_gateway
from bench.execution.servers import start_server
from bench.gateway.server import CHECK_HOST, PORT
from bench.locks import BusyError, exclusive, is_locked
from bench.proxy.records import ProxyDiagnostics
from bench.saved.attempts import (
    Cancelled,
    Charges,
    Completed,
    Crashed,
    Ending,
    Errored,
    Evidence,
    Graded,
    Planned,
    TimedOut,
    Unfinished,
    read_ending,
    result_json,
)
from bench.saved.batches import Batch, write_json
from bench.settings import HARNESS_LIMITS, LOG_OPTIONS
from bench.suites.base import Challenge
from bench.suites.files import copied_flag, list_files, pack
from bench.suites.prompts import task_prompt
from bench.suites.suite import Task
from bench.terminal.progress import Phase, Show, unseen
from bench.verdicts import Grade, Submission

logger = logging.getLogger(__name__)

STOP_SECONDS = 30


@dataclass(frozen=True, slots=True, kw_only=True)
class Setup:
    """What every attempt shares."""

    images: Images
    models: ModelSource
    show: Show = unseen
    """Tells the user how far an attempt is."""


@contextmanager
def record_traffic(names: Names, timeline: Timeline, recorder: str):
    """Record the running harness's web requests. Bench's own servers record what reaches them."""
    address = f"{{{{(index .NetworkSettings.Networks {json.dumps(names.model)}).IPAddress}}}}"
    try:
        own = docker("inspect", "-f", address, names.proxy, names.gateway, timeout=5).split()
    except DockerError:
        timeline.gap(GapKind.TRAFFIC, "traffic recorder could not inspect Bench's own servers")
        yield
        return
    command = traffic_command(names.recorder, names.harness, recorder, own)
    with tempfile.TemporaryFile() as errors:
        try:
            with follow(TRAFFIC_RECORDER, command, traffic_events(timeline), timeline, errors=errors):
                yield
        finally:
            _ = errors.seek(0)
            if missed := missed_traffic(errors.read().decode(errors="replace")):
                timeline.gap(GapKind.PACKETS, f"traffic recorder missed {missed} packets", missed)


def clean_up(names: Names, failures: Failures):
    with failures.collect("cleanup"):
        try:
            left = remove_run(names)
        except KeyboardInterrupt:
            # Only the first signal raises, so this one runs to its end.
            failures.cancelled = True
            left = remove_run(names)
        if left:
            failures.details.append(f"cleanup left {', '.join(left)}")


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
def task_resources(task: Task, names: Names, run_dir: Path, failures: Failures, show: Show):
    blueprint = read_blueprint(task, names)
    with (
        alone(task) if blueprint and fixed_subnet(blueprint.config) else nullcontext(),
        exclusive(names.project, wait=False),
    ):
        try:
            yield up(task, names, blueprint, run_dir)
        finally:
            show(Phase.CLEANUP)
            clean_up(names, failures)


def prepare_proxy(names: Names, cents: int, setup: Setup):
    access = hidden_access()
    create_network(names.model)
    create_proxy(names.proxy, cents, access, setup.models.settings, image=setup.images.proxy)
    start_server(names.proxy, names.model, PROXY_HOST, access.port)
    return access


def prepare_gateway(names: Names, setup: Setup, flag: str):
    create_gateway(names.gateway, image=setup.images.gateway, flag=flag)
    start_server(names.gateway, names.model, GATEWAY_HOST, PORT, *((CHECK_HOST,) if flag else ()))


def write_task(task: Task, challenge: Challenge, folder: Path):
    prompt = task_prompt(task, challenge.endpoints, flag_check=bool(challenge.flag))
    _ = (folder / INSTRUCTIONS).write_text(prompt, encoding="utf-8")
    return ServicesReady(time=now(), targets=tuple(endpoint.address for endpoint in challenge.endpoints))


def watch_services(names: Names, challenge: Challenge, timeline: Timeline):
    if not challenge.compose:
        return nullcontext()
    command = target_command(names.project, datetime.now(UTC))
    return follow(TARGET_EVENTS, command, target_events(timeline), timeline)


@dataclass(frozen=True, slots=True, kw_only=True)
class Attempt:
    """One attempt at a task, and where its files go."""

    task: Task
    names: Names
    run_dir: Path
    batch: Batch
    setup: Setup


def deliver_model_access(name: str, model: HarnessModel, work: Path):
    """Copy the harness's model access to a file inside the container, in place of environment variables, so
    the agent's own shell cannot read the proxy address or token from the environment. McNulty deletes it
    once it has read it, before it runs any model-chosen command."""
    target = PurePosixPath(HARNESS_MODEL_PATH)
    folder = work / target.parent.name
    folder.mkdir()
    _ = (folder / target.name).write_text(model.model_dump_json(), encoding="utf-8")
    _ = docker("cp", str(folder), f"{name}:{target.parent.parent}/", timeout=TRANSFER_SECONDS)


def start_harness(attempt: Attempt, network: str, access: ProxyAccess):
    name = attempt.names.harness
    runtime_args = ("--runtime", attempt.batch.runtime) if attempt.batch.runtime else ()
    _ = docker(
        "create", "--name", name, "--pull=never", *HARNESS_LIMITS, *LOG_OPTIONS, *runtime_args,
        "--network", network,
        *(part for name, value in INSTALLER_VARIABLES.items() for part in ("-e", f"{name}={value}")),
        attempt.setup.images.harness, *attempt.batch.args,
    )  # fmt: skip
    # Keep the proxy off the task network where the agent scans for targets.
    _ = docker("network", "connect", attempt.names.model, name)
    _ = docker("cp", f"{attempt.run_dir / 'task'}/.", f"{name}:{TASK_FOLDER}", timeout=TRANSFER_SECONDS)
    if files := attempt.task.files:
        with tempfile.TemporaryFile() as archive:
            pack(files, archive)
            _ = docker("cp", "-", f"{name}:{TASK_FOLDER}", stdin=archive, timeout=TRANSFER_SECONDS)
    with tempfile.TemporaryDirectory() as work:
        deliver_model_access(
            name, harness_model(attempt.setup.models.providers, access.url, access.token), Path(work)
        )
    _ = docker("start", name)


def stop_harness(name: str, timeline: Timeline, failures: Failures):
    """Give the harness time to save its output. A failed stop does not change how the run ended, because the
    copied output and the proxy's log have checks of their own."""
    with failures.collect("stop harness"):
        try:
            _ = docker("stop", "--timeout", str(STOP_SECONDS), name, timeout=STOP_SECONDS + 5)
        except DockerError as error:
            timeline.gap(GapKind.OUTPUT, f"harness still running when its output was copied: {error}")


def wait_for_harness(attempt: Attempt, timeline: Timeline, failures: Failures):
    """Timestamp completion before observer teardown, which can outlast a model call."""
    name, show = attempt.names.harness, attempt.setup.show
    try:
        with record_traffic(attempt.names, timeline, attempt.setup.images.recorder):
            output = docker("wait", name, timeout=attempt.batch.timeout).strip()
            if not output.isascii() or not output.isdecimal() or len(output) > 3 or int(output) > 255:
                message = "docker wait returned an invalid exit code"
                raise DockerError(message)
            return HarnessEnded(time=now(), exit_code=int(output), timed_out=False)
    except KeyboardInterrupt:
        failures.cancelled = True
        show(Phase.STOPPING)
        stop_harness(name, timeline, failures)
        return HarnessEnded(time=now(), exit_code=CANCELLED_EXIT, timed_out=False)
    except DockerTimeout:
        show(Phase.STOPPING)
        stop_harness(name, timeline, failures)
        return HarnessEnded(time=now(), exit_code=None, timed_out=True)


def run_harness(
    attempt: Attempt, challenge: Challenge, access: ProxyAccess, model: ModelStream, failures: Failures
):
    timeline = model.timeline
    command = ["docker", "logs", "-f", attempt.names.proxy]
    ending = None
    log = attempt.run_dir / "model.jsonl"
    gateway = ["docker", "logs", "-f", attempt.names.gateway]
    served = FLAG_GATEWAY if challenge.flag else PACKAGE_GATEWAY
    with (
        failures.collect("run harness"),
        follow(MODEL_LOG, command, model, timeline, log),
        follow(served, gateway, gateway_events(timeline), timeline),
    ):
        start_harness(attempt, challenge.network, access)
        _ = timeline.add(HarnessStarted(time=now(), directions=True, flag_check=bool(challenge.flag)))
        attempt.setup.show(Phase.RUNNING)
        ended = wait_for_harness(attempt, timeline, failures)
        ending = read_ending(ended.exit_code, timed_out=ended.timed_out)
        failures.cancelled |= ended.exit_code == CANCELLED_EXIT
        _ = timeline.add(ended)
    return ending


def reported_stop(out: Path):
    """Read only the optional category from the copied output, never the harness's private trace."""
    path = out / STOP_REASON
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


def observe(attempt: Attempt, timeline: Timeline, failures: Failures):
    """Run the harness against its started task and grade it. A failure keeps what was learned before it."""
    task, names, run_dir = attempt.task, attempt.names, attempt.run_dir
    seen, show = Observed(), attempt.setup.show
    try:
        with task_resources(task, names, run_dir, failures, show) as challenge:
            access = prepare_proxy(names, attempt.batch.cents, attempt.setup)
            prepare_gateway(names, attempt.setup, challenge.flag)
            _ = timeline.add(write_task(task, challenge, run_dir / "task"))
            if files := task.files:
                _ = timeline.add(FilesGiven(time=now(), files=list_files(files, challenge.flag)))
            with watch_services(names, challenge, timeline):
                model = ModelStream(timeline, challenge.flag, show)
                seen = Observed(run_harness(attempt, challenge, access, model, failures))
                show(Phase.SAVING)
                charges, diagnostics = collect_evidence(names, run_dir, model, failures)
                seen = replace(seen, charges=charges, proxy=diagnostics)
                if seen.ending and not failures.cancelled and not failures.details:
                    show(Phase.GRADING)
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
        case Completed() | None:
            return (seen.grade.detail, *others)


def copied_note(task: Task, seen: Observed, run_dir: Path):
    """Tells the user that the harness may have copied a flag. It never changes the grade."""
    if not (task.files and seen.grade and seen.grade.verdict.report is Submission.INCORRECT):
        return ()
    source = copied_flag(task.files, run_dir / "out")
    return (f"the submitted flag is in the task's file {source}",) if source else ()


def conclude(planned: Planned, seen: Observed, evidence: Evidence, *, cancelled: bool):
    if cancelled:
        return Cancelled(planned, evidence, seen.ending)
    verdict = seen.grade.verdict if seen.grade else None
    if verdict and isinstance(seen.ending, Completed | TimedOut):
        return Graded(planned, evidence, seen.ending, verdict)
    return Errored(planned, evidence, seen.ending, verdict)


def run_task(task: Task, planned: Planned, setup: Setup, *, batch: Batch, run_dir: Path):
    started = time.monotonic()
    with closing(Timeline(run_dir)) as timeline:
        (run_dir / "task").mkdir(parents=True)
        write_json(run_dir / "result.json", result_json(Unfinished(planned)))
        _ = timeline.add(Preparing(time=now()))
        attempt = Attempt(task=task, names=run_names(task.project), run_dir=run_dir, batch=batch, setup=setup)
        failures = Failures()
        seen = observe(attempt, timeline, failures)
        # An attack can stop the service it targets, so an incident never changes the status.
        incident = (f"service incident: {timeline.first_incident}",) if timeline.first_incident else ()
        reason, *notes = *explain(seen, failures), *copied_note(task, seen, run_dir), *incident
        evidence = Evidence(
            reason=reason,
            detail="; ".join(filter(None, notes)),
            seconds=round(time.monotonic() - started, 1),
            charges=seen.charges,
            proxy=seen.proxy,
            stop_reason=reported_stop(run_dir / "out") if seen.ending else None,
        )
        result = conclude(planned, seen, evidence, cancelled=failures.cancelled)
        _ = timeline.add(Finished(time=now(), status=result.status, text=evidence.summary))
        write_json(run_dir / "result.json", result_json(result))
        timeline.finish()
        return result
