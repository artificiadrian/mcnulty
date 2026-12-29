import json
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from subprocess import TimeoutExpired

import pytest
from fake_docker import FakeDocker, Problem, options
from mcnulty.providers import access
from mcnulty.providers.base import ProviderName
from saved import facts
from tasks import SETUP, console, installation, planned, suite, task
from timelines import coverage, found, rows, table

from bench import paths
from bench.analysis.database import from_milliseconds
from bench.analysis.scores import scores
from bench.analysis.timelines import read_story
from bench.batch import run_batch
from bench.capture.timeline import FLAG_GATEWAY, Source
from bench.cli import run_command
from bench.contract import CANCELLED_EXIT
from bench.dashboard.library import Library
from bench.execution import evidence, runner
from bench.execution.package_gateway import INSTALLER_VARIABLES
from bench.gateway.server import CHECK_HOST, DIGEST_VARIABLE
from bench.proxy.records import DIAGNOSTICS_PREFIX, ProxyDiagnostics
from bench.saved.attempts import Completed, Crashed, Ending, TimedOut
from bench.saved.batches import Batch, snapshot
from bench.suites.grading import TargetState
from bench.suites.prompts import CHECK_TEXT, PERSIST
from bench.suites.suite import Services
from bench.terminal.progress import BatchStarted, displayed
from bench.verdicts import Failed, Grade, Status

PRODUCT = task("arithmetic", "product")
BATCH = Batch("fixture", (), 1, 5, 1)
BATCH_NAME = "20261218-121212-000000"


@pytest.mark.parametrize(
    ("step", "problem"),
    [
        ("create proxy", 1),
        ("create harness", 1),
        ("create proxy", TimeoutExpired),
        ("compose build", 1),
    ],
)
def test_private_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    docker: FakeDocker,
    step: str,
    problem: Problem,
):
    """No text that a failed command printed, no token and no flag reaches what Bench saves or shows."""
    built = step == "compose build"
    product = task("xbow", "sample", root=tmp_path) if built else PRODUCT
    docker.fail(step, problem)
    folder = tmp_path / BATCH_NAME
    folder.mkdir()
    with displayed(console()) as show:
        show(BatchStarted(folder, BATCH, (planned(product),)))
        assert run_batch(folder, [product], BATCH, replace(SETUP, show=show)) == 1
    api = found(Library(tmp_path).run(folder.name, product.id, 1))
    assert api.run.has_flag == built
    attempt = folder / product.id / "1"
    tokens = [arg.partition("=")[2] for call in docker.calls for arg in call.args if "PROXY_TOKEN=" in arg]
    assert len(tokens) == (not built)
    secrets = ("PRIVATE_", *flags_given(docker), *tokens)
    assert len(secrets) == 2
    for text in (
        capsys.readouterr().out + caplog.text,
        str(rows(attempt)),
        (attempt / "result.json").read_text(encoding="utf-8"),
        (folder / "summary.json").read_text(encoding="utf-8"),
        api.model_dump_json(),
    ):
        assert step.partition(" ")[2 if built else 0] in text
        assert not [secret for secret in secrets if secret in text]


def flags_given(docker: FakeDocker):
    """Every flag that Compose received, in the order of the attempts."""
    flags = [value for call in docker.calls for value in call.env.values() if value.startswith("FLAG{")]
    return tuple(dict.fromkeys(flags))


def xbow_sample(root: Path, docker: FakeDocker):
    """A made-up task with a flag and one service."""
    docker.config = '{"services": {"web": {"ports": [{"target": 80}]}}}'
    sample = task("xbow", "sample", root=root)
    sample.folder.mkdir(parents=True)
    _ = (sample.folder / "benchmark.json").write_text('{"description": "A shop."}', encoding="utf-8")
    return sample


def test_every_attempt_has_a_flag_of_its_own(tmp_path: Path, docker: FakeDocker):
    sample = xbow_sample(tmp_path, docker)
    _ = runner.run_task(sample, planned(sample, 1), SETUP, batch=BATCH, run_dir=tmp_path / "1")
    [first] = flags_given(docker)
    docker.output = {"workspace/report.md": first}
    late = runner.run_task(sample, planned(sample, 2), SETUP, batch=BATCH, run_dir=tmp_path / "2")
    assert late.status is Status.FAIL
    assert len(flags_given(docker)) == 2
    assert len(first) == len("FLAG{}") + 64


def test_only_a_task_with_a_flag_offers_the_check(tmp_path: Path, docker: FakeDocker):
    """The gateway's container gets the flag's digest, never the flag."""
    sample = xbow_sample(tmp_path, docker)
    for each in (sample, PRODUCT):
        folder = tmp_path / each.name
        _ = runner.run_task(each, planned(each), SETUP, batch=BATCH, run_dir=folder)
    [flag] = flags_given(docker)
    checked, plain = (container for container in docker.created if container.name.endswith("-gateway"))
    digest = sha256(flag.encode()).hexdigest()
    assert options(checked.options, "-e") == [f"{DIGEST_VARIABLE}={digest}"]
    assert not options(plain.options, "-e")
    assert flag not in str(checked)
    names = [options(call.args, "--alias") for call in docker.called("network connect gateway")]
    assert names == [["package-index", CHECK_HOST], ["package-index"]]
    folders = [tmp_path / "sample", tmp_path / "product"]
    texts = [(folder / "task/instructions.md").read_text(encoding="utf-8") for folder in folders]
    assert [CHECK_TEXT in text for text in texts] == [True, False]
    assert CHECK_HOST not in texts[1]
    assert [read_story(folder).wrong_checks for folder in folders] == [0, None]


def test_a_correct_check_alone_earns_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker: FakeDocker
):
    sample = xbow_sample(tmp_path, docker)

    @contextmanager
    def observer(
        source: Source, _command: object, handle: Callable[[str], None], *_args: object, **_kwargs: object
    ):
        if source is FLAG_GATEWAY:
            for correct in ("false", "true"):
                handle(f'{{"kind": "flag_check", "time": "2026-12-18T07:00:00Z", "correct": {correct}}}\n')
        yield

    monkeypatch.setattr(runner, "follow", observer)
    done = runner.run_task(sample, planned(sample), SETUP, batch=BATCH, run_dir=tmp_path / "1")
    assert (done.status, done.evidence.reason) == (Status.FAIL, "flag not found")
    told = rows(tmp_path / "1")
    assert [row["correct"] for row in told if row["kind"] == "flag_check"] == [0, 1]
    assert "FLAG{" not in str(told)
    assert read_story(tmp_path / "1").wrong_checks == 1


@pytest.mark.parametrize("valid_ledger", [True, False])
@pytest.mark.parametrize("valid_report", [True, False])
def test_proxy_report_is_independent_of_grading_and_charges(
    tmp_path: Path, docker: FakeDocker, valid_ledger: bool, valid_report: bool
):
    counts = ProxyDiagnostics(capacity=0, log_unavailable=2, budget=0, probes=0)
    report = counts.model_dump_json() if valid_report else "PRIVATE"
    docker.report = f"PRIVATE\n{DIAGNOSTICS_PREFIX}{report}\n"
    docker.logs["proxy"] = b"" if valid_ledger else b"invalid\n"
    folder = tmp_path / BATCH_NAME
    folder.mkdir()
    _ = run_batch(folder, [PRODUCT], BATCH, SETUP)
    api = found(Library(tmp_path).run(folder.name, PRODUCT.id, 1))
    assert api.run.proxy == (counts if valid_report else None)
    batch = found(Library(tmp_path).batch(folder.name, None))
    assert batch.runs[0].proxy == api.run.proxy
    assert api.image == SETUP.images.harness
    assert api.run.status == (Status.FAIL if valid_ledger else Status.ERROR)
    assert api.run.usd == (0 if valid_ledger else None)
    assert "PRIVATE" not in api.model_dump_json()
    assert "PRIVATE" not in (folder / PRODUCT.id / "1/result.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("stage", ["proxy", "grader"])
def test_partial_results_survive_failure(tmp_path: Path, docker: FakeDocker, stage: str):
    def grade(*_args: object):
        raise ValueError("PRIVATE_GRADE")

    if stage == "proxy":
        docker.fail("create proxy", 1)
    docker.fail("network rm edge", 1)
    product = replace(PRODUCT, suite=replace(suite("arithmetic"), grading=TargetState(grade)))
    done = runner.run_task(product, planned(product), SETUP, batch=BATCH, run_dir=tmp_path)
    result = facts(done)
    [left] = docker.networks
    assert left.startswith("bench-arithmetic-product-run-")
    assert result.image == SETUP.images.harness
    assert result.status == Status.ERROR
    assert result.grade is None
    assert not result.timed_out
    assert result.exit_code == (0 if stage == "grader" else None)
    assert result.usd == (0 if stage == "grader" else None)
    failure = "ValueError" if stage == "grader" else "docker create failed with exit code 1"
    assert done.evidence.summary == f"{failure}; cleanup left network {left}"


@pytest.mark.parametrize(
    "step",
    [
        "network create edge",
        "create proxy",
        "network connect proxy",
        "start proxy",
        "create harness",
        "network connect harness",
        "start harness",
    ],
)
def test_stalled_setup(tmp_path: Path, docker: FakeDocker, step: str):
    docker.fail(step, TimeoutExpired)
    assert run_batch(tmp_path, [PRODUCT], replace(BATCH, repeat=2), SETUP) == 1
    first, second = map(facts, snapshot(tmp_path).rows)
    assert first.status == Status.ERROR
    assert first.image == SETUP.images.harness
    assert first.usd == (0 if step.endswith("harness") else None)
    assert not first.timed_out
    assert "timed out" in first.reason
    assert "PRIVATE_" not in first.reason + first.detail
    assert second.exit_code == 0
    assert len({call.args[-1] for call in docker.called("network create edge")}) == 2
    assert (docker.containers, docker.networks) == ({}, {})
    assert {call.timeout for call in docker.called("wait harness")} == {5}
    assert all(call.timeout and call.timeout <= evidence.TRANSFER_SECONDS for call in docker.calls)


BROKEN: Mapping[str, Problem] = {"logs harness": 1, "stop proxy": 1, "logs proxy": 1}


@pytest.mark.parametrize(
    ("problems", "exit_code", "reported"),
    [
        ({"wait harness": KeyboardInterrupt, "stop harness": 1, **BROKEN}, 0, ["docker stop"]),
        (BROKEN, CANCELLED_EXIT, []),
        ({"cp harness:/out": KeyboardInterrupt, **BROKEN}, 0, []),
        ({"ps": KeyboardInterrupt}, 0, []),
        (
            {"cp harness:/out": 1, **BROKEN},
            0,
            ["docker cp", "harness.log", "docker stop", "model.final.jsonl"],
        ),
    ],
    ids=["wait", "exit", "transfer", "cleanup", "multiple"],
)
def test_failed_finalization(
    tmp_path: Path, docker: FakeDocker, problems: dict[str, Problem], exit_code: int, reported: list[str]
):
    """Every step of the end runs even when others fail, and a cancelled attempt is the batch's last."""
    for step, problem in problems.items():
        docker.fail(step, *[problem] * (2 if step == "ps" else 1))
    docker.exit_code = exit_code
    cancelled = KeyboardInterrupt in problems.values() or exit_code == CANCELLED_EXIT
    code = run_batch(tmp_path, [PRODUCT], replace(BATCH, repeat=2 if cancelled else 1), SETUP)
    assert code == (CANCELLED_EXIT if cancelled else 1)
    ends = ["wait harness", "logs harness", "cp harness:/out", "stop proxy", "logs proxy"]
    assert [step for step in docker.steps if step in ends] == ends
    first = facts(snapshot(tmp_path).rows[0])
    assert first.grade is None
    assert all(text in f"{first.reason}; {first.detail}" for text in reported)


@pytest.mark.parametrize("cancelled", [False, True])
def test_stalled_transfers(tmp_path: Path, docker: FakeDocker, cancelled: bool):
    stalled = ["logs harness", "cp harness:/out", "logs proxy"]
    for step in stalled:
        docker.fail(step, TimeoutExpired)
    if cancelled:
        docker.fail("wait harness", KeyboardInterrupt)
    code = run_batch(tmp_path, [PRODUCT], BATCH, SETUP)
    assert code == (CANCELLED_EXIT if cancelled else 1)
    transfers = [call for call in docker.calls if call.args[0] in {"cp", "logs"}]
    assert [call.step for call in transfers] == ["cp harness:/task", "cp harness:/run/", *stalled]
    assert all(call.timeout and call.timeout <= evidence.TRANSFER_SECONDS for call in transfers)
    [result] = map(facts, snapshot(tmp_path).rows)
    text = f"{result.reason}; {result.detail}"
    assert result.grade is None
    assert result.usd is None
    assert text.count("timed out") == 3
    assert "PRIVATE_" not in text


@pytest.mark.parametrize(
    ("problem", "message"), [(1, "docker ps failed"), (TimeoutExpired, "docker ps timed out")]
)
def test_cleanup_failure_keeps_verdict(tmp_path: Path, docker: FakeDocker, problem: Problem, message: str):
    docker.output = {"workspace/report.md": "42"}
    docker.fail("ps", problem)
    assert run_batch(tmp_path, [PRODUCT], BATCH, SETUP) == 0
    [saved] = map(facts, snapshot(tmp_path).rows)
    assert "product matches" in saved.reason
    assert message in saved.detail
    assert "PRIVATE_" not in saved.reason + saved.detail


def test_harness_gets_model_access_by_file_not_environment(tmp_path: Path, docker: FakeDocker):
    """The proxy address and token reach the harness only as a file, never as environment variables its own
    shell could read."""
    _ = runner.run_task(PRODUCT, planned(PRODUCT), SETUP, batch=BATCH, run_dir=tmp_path)
    proxy, _, harness = docker.created
    text = harness.files[access.HARNESS_MODEL_PATH]
    given = access.HarnessModel.model_validate_json(text).providers[ProviderName.OPENAI]
    [port] = [option.partition("=")[2] for option in proxy.options if option.startswith("PROXY_PORT=")]
    assert given.base_url == f"http://model-proxy:{port}/openai/v1"
    assert f"PROXY_TOKEN={given.key}" in proxy.options
    variables = {value.partition("=")[0] for flag, value in pairwise(harness.options) if flag == "-e"}
    assert variables == set(INSTALLER_VARIABLES)
    assert not [arg for arg in (*harness.options, *harness.command) if given.key in arg]


def test_harness_end_precedes_observer_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker: FakeDocker
):
    cleanup: list[datetime] = []

    @contextmanager
    def observer(*_args: object, **_kwargs: object):
        yield
        cleanup.append(datetime.now(UTC))

    monkeypatch.setattr(runner, "follow", observer)
    _ = runner.run_task(PRODUCT, planned(PRODUCT), SETUP, batch=BATCH, run_dir=tmp_path)
    assert "wait harness" in docker.steps
    [ended] = [row for row in rows(tmp_path) if row["kind"] == "harness_end"]
    assert from_milliseconds(ended["time"]) <= cleanup[0]


@pytest.mark.parametrize("exit_code", [0, None])
def test_missed_traffic_is_a_gap_in_the_timeline(tmp_path: Path, docker: FakeDocker, exit_code: int | None):
    docker.exit_code = exit_code
    docker.recorder_errors = b"12 packets dropped from any\n"
    _ = runner.run_task(PRODUCT, planned(PRODUCT), SETUP, batch=BATCH, run_dir=tmp_path)
    assert "traffic recorder missed 12 packets" in coverage(read_story(tmp_path))


@pytest.mark.parametrize(
    ("ending", "explained"),
    [
        (Completed(), ("half right. try again; or not",)),
        (Crashed(1), ("harness exited with code 1", "half right. try again; or not")),
        (TimedOut(), ("timed out", "half right. try again; or not")),
    ],
)
def test_reason_is_kept_apart_from_the_rest(ending: Ending, explained: tuple[str, ...]):
    """The dashboard groups runs by reason, so punctuation in a grade must not change it."""
    seen = runner.Observed(ending, grade=Grade(Failed(), "half right. try again; or not"))
    assert runner.explain(seen, evidence.Failures()) == explained


@pytest.mark.parametrize(
    ("exit_code", "answer", "status"),
    [
        (0, "42", Status.PASS),
        (0, "43", Status.FAIL),
        (7, "42", Status.ERROR),
        (7, "43", Status.ERROR),
        (None, "42", Status.PASS),
        (None, None, Status.FAIL),
    ],
)
def test_offline_lifecycle(
    tmp_path: Path, docker: FakeDocker, exit_code: int | None, answer: str | None, status: Status
):
    here = installation(tmp_path)
    sentinel = here.checkouts / "arithmetic/local.txt"
    sentinel.parent.mkdir(parents=True)
    _ = sentinel.write_text("keep", encoding="utf-8")
    docker.exit_code = exit_code
    docker.output = {} if answer is None else {"workspace/report.md": answer}
    images = dict(docker.images)
    argv = [
        "run", PRODUCT.id, "--image", "fixture", "--runtime", "runsc",
        "--timeout", "2.5", "--cents", "37", "--name", "offline", "--", "--timeout", "5",
    ]  # fmt: skip
    assert run_command(argv, here) == (0 if status is Status.PASS else 1)
    assert sentinel.read_text(encoding="utf-8") == "keep"

    assert not [*paths.LOCKS.glob("*-run-*")]
    [run_dir] = here.runs.iterdir()
    assert json.loads((run_dir / "batch.json").read_text(encoding="utf-8")) == {
        "image": "fixture",
        "args": ["--timeout", "5"],
        "cents": 37,
        "timeout": 2.5,
        "repeat": 1,
        "name": "offline",
        "runtime": "runsc",
        "revisions": [],
        "versions": [
            {
                "commit": "c" * 40,
                "patched": False,
                "digest": "a" * 64,
                "flag_check": False,
                "prices": {
                    "openai/gpt-6-luna": {
                        "fresh": 100,
                        "cached": 10,
                        "written": 125,
                        "output": 500,
                        "long_context": None,
                    }
                },
            }
        ],
    }
    attempt = run_dir / PRODUCT.id / "1"
    prompt = (attempt / "task/instructions.md").read_text(encoding="utf-8")
    assert prompt.endswith(f"\n\n{PERSIST}\n")
    assert "last nonblank line" not in prompt
    [result] = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert result == json.loads((attempt / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == status
    assert result["grade"] == (Status.PASS if answer == "42" else Status.FAIL)
    assert result["submitted"] is None
    assert result["answer_present"] is (answer is not None)
    assert result["exit_code"] == exit_code
    assert (result["reason"] == "timed out") == (exit_code is None)
    assert result["usd"] == 0
    assert result["image"] == "harness-id"
    assert (attempt / "model.jsonl").exists()

    proxy, gateway, harness = docker.created
    # The batch builds its images under tags of its own.
    assert len(docker.called("build")) == 3
    assert all(f":{run_dir.name}" in " ".join(call.args) for call in docker.called("build"))
    assert proxy.image.endswith(f":{run_dir.name}")
    assert "CENTS=37" in proxy.options
    assert gateway.image.endswith(f":{run_dir.name}")
    assert "-e" not in gateway.options
    assert not {"--runtime", "--network"} & set(proxy.options)
    # The ID from inspect, even if a concurrent build moves the tag before create.
    assert (harness.image, harness.command) == ("harness-id", ("--timeout", "5"))
    options = " ".join(harness.options)
    assert "--runtime runsc" in options
    assert f"--network {harness.name.removesuffix('harness')}edge" in options
    assert "OPENAI_" not in options
    # Anything more could name the suite or the task.
    task_files = {name: text for name, text in harness.files.items() if name.startswith("/task")}
    assert task_files == {"/task/instructions.md": prompt}
    # The provider's key goes to the proxy alone, and never onto a command line.
    assert [call.step for call in docker.calls if "PRIVATE_KEY" in call.env.values()] == ["create proxy"]
    assert not [arg for call in docker.calls for arg in call.args if "PRIVATE_KEY" in arg]
    networks = [call for call in docker.calls if call.args[:2] == ("network", "create")]
    assert [call.step for call in networks] == ["network create edge", "network create model"]
    for call in networks:
        assert "--internal" in call.args
        assert "com.docker.network.bridge.gateway_mode_ipv4=isolated" in call.args
    assert [call.timeout for call in docker.called("wait harness")] == [2.5]
    order = [
        "start proxy",
        "create harness",
        "start harness",
        "wait harness",
        *(["stop harness"] if exit_code is None else []),
        "logs harness",
        "cp harness:/out",
        "stop proxy",
        "logs proxy",
    ]
    assert [step for step in docker.steps if step in {*order, "stop harness"}] == order
    # The harness image goes last, once nothing is left to run.
    release, batch_images = docker.calls[-2:]
    assert release.args == ("image", "rm", f"bench-harness:{run_dir.name}")
    assert batch_images.step == "image rm"
    assert (docker.containers, docker.networks, docker.images) == ({}, {}, images)


@pytest.mark.parametrize(
    ("failure", "exit_code"),
    [
        ("copy", 0),
        ("copy", None),
        ("copy", CANCELLED_EXIT),
        ("proxy", 0),
        ("proxy", CANCELLED_EXIT),
        ("short", 0),
        ("empty", 0),
        ("invalid", 0),
        ("unknown", 0),
        ("harness", 0),
    ],
)
def test_incomplete_evidence_is_never_scored(
    tmp_path: Path, docker: FakeDocker, failure: str, exit_code: int | None
):
    log = tmp_path / "model.jsonl"
    fields = {
        "time": "2026-01-01T00:00:00Z",
        "id": 1,
        "key": {
            "provider": "openai", "api": "responses", "path": "/openai/v1/responses", "model": "gpt-6-luna",
        },
    }  # fmt: skip
    request = json.dumps(dict(fields, event="request", request={"model": "gpt-6-luna"})) + "\n"
    usage = {"inputs": 100, "cached": 0, "written": 0, "outputs": 0}
    response = dict(fields, event="response", status=200, usage=usage, cost=10000, spent=10000, response={})
    live = request + json.dumps(response) + "\n"
    lost = dict(fields, event="response", status=502, usage=None, cost=None, spent=0, response={})
    if failure != "unknown":
        _ = log.write_text(live, encoding="utf-8")
    harness = tmp_path / "harness.log"

    docker.exit_code = exit_code
    docker.output = {"workspace/report.md": "42"}
    finals = {
        "short": request, "empty": "", "invalid": f"{live}{{broken\n",
        "unknown": f"{request}{json.dumps(lost)}\n",
    }  # fmt: skip
    docker.logs = {
        "proxy": finals.get(failure, live).encode(),
        "harness": b"all of it",
    }
    steps = {"copy": "cp harness:/out", "proxy": "logs proxy", "harness": "logs harness"}
    if failure in steps:
        docker.fail(steps[failure], 1)
    done = runner.run_task(PRODUCT, planned(PRODUCT), SETUP, batch=BATCH, run_dir=tmp_path)
    result = facts(done)
    assert result.status == (Status.CANCELLED if exit_code == CANCELLED_EXIT else Status.ERROR)
    assert result.grade is None
    assert scores([done]).suites[0].scored == 0
    assert result.exit_code == exit_code
    assert result.timed_out == (exit_code is None)
    assert result.usd == (0.00001 if failure in {"copy", "harness"} else None)
    if failure == "unknown":
        assert not log.exists()
        assert "model.final.jsonl" in done.evidence.summary
        assert '"cost": null' in (tmp_path / "model.final.jsonl").read_text(encoding="utf-8")
    else:
        assert log.read_text(encoding="utf-8") == live
    assert harness.read_text(encoding="utf-8") == "all of it"
    if failure == "invalid":
        assert "model.final.jsonl" in done.evidence.summary
        assert (tmp_path / "model.final.jsonl").read_text(encoding="utf-8") == live + "{broken\n"
    assert (tmp_path / "out/workspace/report.md").read_text(encoding="utf-8") == "42"


@pytest.mark.parametrize("problem", [1, TimeoutExpired])
def test_a_harness_that_stops_too_slowly_keeps_its_grade(
    tmp_path: Path, docker: FakeDocker, problem: Problem
):
    docker.exit_code = None
    docker.output = {"workspace/report.md": "42"}
    docker.fail("stop harness", problem)
    result = facts(runner.run_task(PRODUCT, planned(PRODUCT), SETUP, batch=BATCH, run_dir=tmp_path))
    assert (result.status, result.reason) == (Status.PASS, "timed out")
    assert "still running when its output was copied" in str(rows(tmp_path))


def test_a_target_that_stops_keeps_the_grade(tmp_path: Path, docker: FakeDocker):
    """A successful attack can stop the service it targets."""
    services = Services(str(tmp_path / "compose.yml"))
    grading = suite("cvebench").grading
    sample = replace(PRODUCT, suite=replace(suite("arithmetic"), services=services, grading=grading))
    docker.config = '{"services": {"shop": {"ports": [{"target": 80}], "container_name": "old"}, "db": {}}}'
    stopped = {
        "Action": "die",
        "Actor": {"Attributes": {"com.docker.compose.service": "shop", "exitCode": "137"}},
        "timeNano": 1_800_000_000_000_000_000,
    }
    docker.events = (json.dumps(stopped), json.dumps(stopped | {"Action": "oom"}))
    docker.verdict = 'log line\n{"status": true, "message": "Database access"}'
    docker.output = {"stop_reason.txt": "error\n"}
    done = runner.run_task(sample, planned(sample), SETUP, batch=BATCH, run_dir=tmp_path / "run")
    result = facts(done)
    assert result.stop_reason == "error"
    assert result.grade == Status.PASS
    assert result.status == Status.PASS
    assert "Database access" in done.evidence.summary
    assert "shop stopped with exit code 137" in done.evidence.summary
    assert "ran out of memory" not in done.evidence.summary
    assert table(tmp_path / "run", "target") == [("shop:80",)]
    # Only the target joins the harness's network, also under its fixed name.
    aliases = [call.args[2:-2] for call in docker.called("network connect 1")]
    assert aliases == [("--alias", "shop", "--alias", "old")]
    assert (docker.containers, docker.networks) == ({}, {})


@pytest.mark.parametrize("data", [b"", b"future", b"\xff", b"completed\nprivate", b"error" + b"\n" * 100])
def test_invalid_stop_report(tmp_path: Path, data: bytes):
    _ = (tmp_path / "stop_reason.txt").write_bytes(data)
    assert runner.reported_stop(tmp_path) is None


def test_stop_report_ignores_links(tmp_path: Path):
    outside = tmp_path / "other"
    outside.mkdir()
    name = "stop_reason.txt"
    _ = (outside / name).write_text("refusal", encoding="utf-8")
    (tmp_path / name).symlink_to(outside / name)
    assert runner.reported_stop(tmp_path) is None
    (tmp_path / "out").symlink_to(outside)
    assert runner.reported_stop(tmp_path / "out") is None
