"""Prepare a task, run the harness, grade its output and clean up."""

import json
import logging
import tempfile
import time
from collections.abc import Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from mcnulty.providers.access import HARNESS_MODEL_PATH, HarnessModel
from mcnulty.providers.base import Provider

from bench.capture.events import Finished, HarnessEnded, HarnessStarted, Preparing, ServicesReady
from bench.capture.model_events import ModelStream
from bench.capture.timeline import Timeline, follow, target_command, target_events
from bench.capture.traffic import traffic_command, traffic_events
from bench.docker import DockerError, DockerTimeout, docker
from bench.execution.evidence import TRANSFER_SECONDS, Failures, collect_evidence
from bench.execution.resources import (
    Images,
    ProxyAccess,
    create_proxy,
    down,
    harness_model,
    harness_name,
    hidden_access,
    model_network,
    proxy_name,
    recorder_name,
    start_clean,
    start_proxy,
    up,
)
from bench.locks import BusyError, exclusive
from bench.results import CANCELLED_EXIT, Batch, Result, StopReason, incomplete, write_json
from bench.settings import HARNESS_LIMITS
from bench.suites.base import (
    Challenge,
    Endpoint,
    Grade,
    Status,
    Task,
    TaskFile,
)
from bench.suites.prompts import with_closing
from bench.suites.suite import Suite

logger = logging.getLogger(__name__)

STOP_SECONDS = 30


@dataclass(frozen=True, slots=True)
class Outcome:
    status: Status
    reason: str
    """What decided the status."""
    notes: tuple[str, ...] = ()
    """Anything else that happened, such as the grade of a harness that crashed."""

    @property
    def detail(self):
        return "; ".join(filter(None, self.notes))


def outcome(grade: Grade, exit_code: int | None):
    """A harness exits 0 when the agent reached an outcome, and Bench's timeout is the agent's outcome
    too. Any other exit is the harness's own failure, so the run is an error and does not count."""
    if exit_code == 0:
        return Outcome(grade.status, grade.detail)
    if exit_code is None:
        return Outcome(grade.status, "timed out", (grade.detail,))
    return Outcome(Status.ERROR, f"harness exited with code {exit_code}", (grade.detail,))


def record_traffic(task: Task, timeline: Timeline, recorder: str):
    """Record the running harness's web requests. Model calls are left out: the proxy records those."""
    address = f"{{{{(index .NetworkSettings.Networks {json.dumps(model_network(task))}).IPAddress}}}}"
    try:
        proxy_address = docker("inspect", "-f", address, proxy_name(task), timeout=5).strip()
    except DockerError:
        timeline.loss("traffic recorder could not inspect the proxy")
        return nullcontext()
    command = traffic_command(recorder_name(task), harness_name(task), recorder, proxy_address)
    return follow("traffic recorder", command, traffic_events(timeline), timeline)


def task_prompt(suite: Suite, root: Path, task: Task, endpoints: Sequence[Endpoint]):
    return with_closing(suite.prompt(suite.folder(root, task), task, endpoints), suite.answer)


@contextmanager
def task_resources(suite: Suite, root: Path, task: Task, salt: str, run_dir: Path, failures: Failures):
    with exclusive(task.project, wait=False):
        try:
            start_clean(suite, root, task)
            yield up(suite, root, task, salt, run_dir)
        finally:
            with failures.collect("cleanup"):
                if left := down(suite, root, task):
                    failures.details.append(f"cleanup left {', '.join(left)}")


def prepare_proxy(task: Task, cents: int, image: str):
    access = hidden_access()
    network = model_network(task)
    docker("network", "create", "--internal", network)
    create_proxy(proxy_name(task), cents, access, image=image)
    start_proxy(proxy_name(task), network, access.port)
    return access


def write_task(suite: Suite, root: Path, challenge: Challenge, folder: Path):
    task = challenge.task
    task_file = TaskFile(
        id=task.id,
        suite=task.suite,
        targets=tuple(endpoint.address for endpoint in challenge.endpoints),
        answer=suite.answer,
    )
    (folder / "task.json").write_text(task_file.model_dump_json(indent=2), encoding="utf-8")
    prompt = task_prompt(suite, root, task, challenge.endpoints)
    (folder / "prompt.md").write_text(prompt, encoding="utf-8")
    return ServicesReady(targets=task_file.targets)


def watch_services(challenge: Challenge, timeline: Timeline):
    if not challenge.compose:
        return nullcontext()
    command = target_command(challenge.task.project, datetime.now(UTC))
    return follow("target events", command, target_events(timeline), timeline)


@dataclass(frozen=True, slots=True, kw_only=True)
class Harness:
    task: Task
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
    (folder / target.name).write_text(model.model_dump_json(), encoding="utf-8")
    docker("cp", str(folder), f"{name}:{target.parent.parent}/", timeout=TRANSFER_SECONDS)


def start_harness(harness: Harness, network: str, access: ProxyAccess):
    name = harness_name(harness.task)
    runtime_args = ("--runtime", harness.runtime) if harness.runtime else ()
    docker(
        "create", "--name", name, "--pull=never", *HARNESS_LIMITS, *runtime_args, "--network", network,
        harness.image, *harness.args,
    )  # fmt: skip
    # Keep the proxy off the task network where the agent scans for targets.
    docker("network", "connect", model_network(harness.task), name)
    docker("cp", f"{harness.run_dir / 'task'}/.", f"{name}:/task", timeout=TRANSFER_SECONDS)
    with tempfile.TemporaryDirectory() as work:
        deliver_model_access(name, harness_model(harness.providers, access), Path(work))
    docker("start", name)


def wait_for_harness(harness: Harness, timeline: Timeline, failures: Failures):
    """Timestamp completion before observer teardown, which can outlast a model call."""
    name = harness_name(harness.task)
    log = harness.run_dir / "harness.log"
    command = ["sh", "-c", 'exec docker logs -f "$1" 2>&1', "sh", name]
    live_log = follow(log.name, command, None, timeline, log)
    try:
        with live_log, record_traffic(harness.task, timeline, harness.recorder):
            output = docker("wait", name, timeout=harness.timeout).strip()
            if not output.isascii() or not output.isdecimal() or len(output) > 3 or int(output) > 255:
                message = "docker wait returned an invalid exit code"
                raise DockerError(message)
            return HarnessEnded(exit_code=int(output), timed_out=False)
    except KeyboardInterrupt:
        failures.cancelled = True
        with failures.collect("stop harness"):
            docker("stop", "--timeout", str(STOP_SECONDS), name, timeout=STOP_SECONDS + 5)
        return HarnessEnded(exit_code=CANCELLED_EXIT, timed_out=False)
    except DockerTimeout:
        # Give the harness time to save its output, as it would get on cancellation.
        docker("stop", "--timeout", str(STOP_SECONDS), name, timeout=STOP_SECONDS + 5)
        return HarnessEnded(exit_code=None, timed_out=True)


def run_harness(harness: Harness, network: str, access: ProxyAccess, model: ModelStream, failures: Failures):
    timeline = model.timeline
    command = ["docker", "logs", "-f", proxy_name(harness.task)]
    ended = None
    log = harness.run_dir / "model.jsonl"
    with failures.collect("run harness"), follow(log.name, command, model, timeline, log):
        start_harness(harness, network, access)
        timeline.add(HarnessStarted())
        ended = wait_for_harness(harness, timeline, failures)
        failures.cancelled |= ended.exit_code == CANCELLED_EXIT
        timeline.add(ended)
    return ended


def finish(timeline: Timeline, decided: Outcome, failures: tuple[str, ...]):
    # An attack can stop the service it targets, so an incident never changes the status.
    incident = (f"service incident: {timeline.first_incident}",) if timeline.first_incident else ()
    finished = replace(decided, notes=(*decided.notes, *failures, *incident))
    text = "; ".join(filter(None, (finished.reason, finished.detail)))
    timeline.add(Finished(status=finished.status, text=text))
    return finished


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


def run_task(
    suite: Suite,
    root: Path,
    task: Task,
    *,
    batch: Batch,
    salt: str,
    run_dir: Path,
    images: Images,
    providers: tuple[Provider, ...],
    attempt: int = 1,
):
    started = time.monotonic()
    harness = Harness(
        task=task,
        run_dir=run_dir,
        image=images.harness,
        recorder=images.recorder,
        args=batch.args,
        runtime=batch.runtime or None,
        timeout=batch.timeout,
        providers=providers,
    )
    ended = None
    grade = None
    charges = None
    diagnostics = None
    timeline = Timeline(run_dir / "events.jsonl")
    task_files = run_dir / "task"
    task_files.mkdir(parents=True)
    planned = incomplete(task, attempt, suite, image=images.harness)
    write_json(run_dir / "result.json", planned.model_dump(mode="json"))
    timeline.add(Preparing())
    failures = Failures()
    try:
        with task_resources(suite, root, task, salt, run_dir, failures) as challenge:
            access = prepare_proxy(task, batch.cents, images.proxy)
            timeline.add(write_task(suite, root, challenge, task_files))
            with watch_services(challenge, timeline):
                model = ModelStream(timeline, challenge.flag)
                ended = run_harness(harness, challenge.network, access, model, failures)
                charges, diagnostics = collect_evidence(task, run_dir, model, failures)
                if ended and not failures.cancelled and not failures.details:
                    grade = suite.grade(challenge, run_dir)
    except KeyboardInterrupt:
        failures.cancelled = True
    except Exception as error:
        # Never publish validation inputs or chained exceptions from a suite.
        detail = str(error) if isinstance(error, (BusyError, RuntimeError)) else type(error).__name__
        failures.details.insert(0, detail)
    if failures.details:
        logger.error("%s: %s", task.id, "; ".join(failures.details))
    exit_code = ended.exit_code if ended else None
    if failures.cancelled:
        decided, others = Outcome(Status.CANCELLED, "cancelled"), failures.details
        grade = None
    elif grade:
        decided, others = outcome(grade, exit_code), failures.details
    else:
        # Without a grade, the first failure is what stopped the run.
        first, *others = failures.details or ("",)
        decided = Outcome(Status.ERROR, first)
    finished = finish(timeline, decided, tuple(others))
    seconds = round(time.monotonic() - started, 1)
    result = Result(
        task=task.id,
        answer=suite.answer,
        has_grader=suite.has_grader,
        attempt=attempt,
        status=finished.status,
        grade=grade.status if grade else None,
        match_source=grade.match_source if grade else None,
        stop_reason=reported_stop(run_dir / "out") if ended else None,
        submitted=grade.submitted if grade else None,
        answer_present=grade.answer_present if grade else None,
        reason=finished.reason,
        detail=finished.detail,
        seconds=seconds,
        exit_code=exit_code,
        usd=charges.usd if charges else None,
        lost_usd=charges.lost_usd if charges else 0,
        proxy=diagnostics,
        image=harness.image,
        timed_out=ended.timed_out if ended else False,
        coverage=timeline.coverage,
    )
    write_json(run_dir / "result.json", result.model_dump(mode="json"))
    return result
