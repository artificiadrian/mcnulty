import json
import subprocess
import sys
from collections.abc import Callable
from compression import zstd
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

import pytest
from conftest import WriteOutput
from mcnulty.providers import access
from mcnulty.providers.base import ProviderName
from saved import facts
from tasks import SETUP, planned, suite, task

from bench import cli, paths
from bench.archive import packed
from bench.attempts import Completed, Crashed, Ending, TimedOut
from bench.batch import run_batch
from bench.dashboard.library import Library
from bench.execution import compose, evidence, model_proxy, names, runner
from bench.execution.names import Names
from bench.execution.runner import run_task
from bench.proxy.records import DIAGNOSTICS_PREFIX, ProxyDiagnostics
from bench.results import CANCELLED_EXIT, Batch, read_settings, scores
from bench.suites.base import Challenge, Endpoint, Failed, Grade, Status
from bench.suites.grading import TargetState
from bench.suites.prompts import PERSIST


@pytest.mark.parametrize("stage", ["proxy", "harness", "build", "timeout"])
def test_private_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, stage: str
):
    product = task("xbow", "sample") if stage == "build" else task("arithmetic", "product")
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(paths, "SALT", tmp_path / ".salt")
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    monkeypatch.setattr(model_proxy.secrets, "token_urlsafe", lambda _: "PRIVATE_TOKEN")
    monkeypatch.setattr(compose, "flag_for", lambda *_args: "PRIVATE_FLAG")

    def command(args: list[str], **_kwargs: object):
        if "config" in args:
            return subprocess.CompletedProcess(args, 0, stdout='{"services": {}}')
        if args[1] == "create" and stage == "timeout":
            error = subprocess.TimeoutExpired(args, 5, "PRIVATE_OUT", "PRIVATE_ERR")
            raise error from OSError("PRIVATE_NEST")
        if "build" in args or (args[1] == "create" and args[3].endswith(stage)):
            return subprocess.CompletedProcess(args, 2, stdout="PRIVATE_OUT", stderr="PRIVATE_ERR")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", command)
    folder = tmp_path / "20261218-121212-000000"
    folder.mkdir()
    assert run_batch(folder, [product], Batch("fixture", (), 1, 5, 1), SETUP) == 1
    api = Library(tmp_path).run(folder.name, product.id, 1)
    assert api
    assert api.run.has_flag == (stage == "build")
    operation = "build" if stage == "build" else "create"
    attempt = folder / product.id / "1"
    for text in (
        caplog.text,
        zstd.decompress(packed(attempt / "events.jsonl").read_bytes()).decode(),
        (attempt / "result.json").read_text(encoding="utf-8"),
        (folder / "summary.json").read_text(encoding="utf-8"),
        api.model_dump_json(),
    ):
        assert "PRIVATE_" not in text
        assert operation in text


@pytest.mark.parametrize("valid_ledger", [True, False])
@pytest.mark.parametrize("valid_report", [True, False])
def test_proxy_report_is_independent_of_grading_and_charges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    write_output: WriteOutput,
    valid_ledger: bool,
    valid_report: bool,
):
    product = task("arithmetic", "product")
    counts = ProxyDiagnostics(capacity=0, log_unavailable=2, budget=0, probes=0)
    report = counts.model_dump_json() if valid_report else "PRIVATE"
    folder = tmp_path / "20261218-121212-000000"
    run_dir = folder / product.id / "1"

    def command(args: list[str], **kwargs: object):
        stderr = ""
        if args[1] == "cp" and args[2].endswith(":/out"):
            write_output(kwargs["stdout"], {})
        if args[1] == "logs" and args[2].endswith("-proxy"):
            stderr = f"PRIVATE\n{DIAGNOSTICS_PREFIX}{report}\n"
            if not valid_ledger:
                _ = (run_dir / "model.final.jsonl").write_text("invalid\n", encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, stdout="0" if args[1] == "wait" else "", stderr=stderr)

    monkeypatch.setattr(subprocess, "run", command)
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    folder.mkdir()
    _ = run_batch(folder, [product], Batch("fixture", (), 1, 5, 1), SETUP)
    api = Library(tmp_path).run(folder.name, product.id, 1)
    assert api
    assert api.run.proxy == (counts if valid_report else None)
    batch = Library(tmp_path).batch(folder.name, None)
    assert batch
    assert batch.runs[0].proxy == api.run.proxy
    assert api.image == SETUP.images.harness
    assert api.run.status == (Status.FAIL if valid_ledger else Status.ERROR)
    assert api.run.usd == (0 if valid_ledger else None)
    assert "PRIVATE" not in api.model_dump_json()
    assert "PRIVATE" not in (run_dir / "result.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("stage", ["proxy", "grader"])
def test_partial_results_survive_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_output: WriteOutput, stage: str
):
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    removed: list[names.Names] = []

    def command(args: list[str], **kwargs: object):
        if args[1] == "cp" and args[2].endswith(":/out"):
            write_output(kwargs["stdout"], {})
        failed = stage == "proxy" and args[1] == "create"
        value = "0" if args[1] == "wait" else ""
        return subprocess.CompletedProcess(args, int(failed), stdout=value)

    def grade(*_args: object):
        raise ValueError("PRIVATE_GRADE")

    def cleanup(names: names.Names):
        with pytest.raises(cli.BusyError), runner.exclusive(names.project, wait=False):
            pytest.fail("cleanup must hold the run's lock")
        removed.append(names)
        return ["resource"]

    monkeypatch.setattr(subprocess, "run", command)
    product = replace(
        task("arithmetic", "product"), suite=replace(suite("arithmetic"), grading=TargetState(grade))
    )
    monkeypatch.setattr(runner, "down", cleanup)
    done = runner.run_task(
        product, planned(product), SETUP, batch=Batch("fixture", (), 1, 5, 1), run_dir=tmp_path
    )
    result = facts(done)
    [names] = removed
    assert names.project.startswith("bench-arithmetic-product-run-")
    assert result.image == SETUP.images.harness
    assert result.status == Status.ERROR
    assert result.grade is None
    assert not result.timed_out
    assert result.exit_code == (0 if stage == "grader" else None)
    assert result.usd == (0 if stage == "grader" else None)
    failure = "ValueError" if stage == "grader" else "docker create failed with exit code 1"
    assert done.evidence.summary == f"{failure}; cleanup left resource"


@pytest.mark.parametrize(
    "stage",
    [
        "network create",
        "proxy create",
        "proxy connect",
        "proxy start",
        "harness create",
        "harness connect",
        "harness start",
    ],
)
def test_stalled_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str):
    product = task("arithmetic", "product")
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    cleaned: list[names.Names] = []

    def command(args: list[str], timeout: float | None = None, **_kwargs: object):
        assert timeout
        assert 0 < timeout <= max(evidence.TRANSFER_SECONDS, 60)
        action = " ".join(args[1:3])
        if args[1] in {"create", "start"} or action == "network connect":
            name = args[3] if args[1] == "create" else args[-1]
            action = f"{name.rsplit('-', 1)[-1]} {args[2] if args[1] == 'network' else args[1]}"
        if not cleaned and stage == action:
            raise subprocess.TimeoutExpired(args, timeout, "PRIVATE_OUT", "PRIVATE_ERR")
        if args[1] == "wait":
            assert timeout == 5
        value = "0" if args[1] == "wait" else ""
        return subprocess.CompletedProcess(args, 0, stdout=value)

    def cleanup(names: names.Names):
        with pytest.raises(cli.BusyError), runner.exclusive(names.project, wait=False):
            pytest.fail("cleanup must hold the run's lock")
        cleaned.append(names)
        return tuple[str, ...]()

    monkeypatch.setattr(subprocess, "run", command)
    monkeypatch.setattr(runner, "down", cleanup)
    assert run_batch(tmp_path, [product], Batch("fixture", (), 1, 5, 2), SETUP) == 1
    first, second = map(facts, cli.snapshot(tmp_path).rows)
    assert len(set(cleaned)) == 2
    assert first.status == Status.ERROR
    assert first.image == SETUP.images.harness
    assert first.usd == (0 if stage.startswith("harness") else None)
    assert not first.timed_out
    assert "timed out" in first.reason
    assert "PRIVATE_" not in first.reason + first.detail
    assert second.exit_code == 0


@pytest.mark.parametrize("stage", ["wait", "exit", "transfer", "cleanup", "multiple"])
def test_failed_finalization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str):
    product = task("arithmetic", "product")
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    seen: list[str] = []

    def command(args: list[str], **_kwargs: object):
        action = args[1]
        failed = False
        if stage == "cleanup" and "wait" in seen and action == "ps":
            raise KeyboardInterrupt
        seen.append(action)
        if action == "wait" and stage == "wait":
            raise KeyboardInterrupt
        if action == "cp" and args[2].endswith(":/out"):
            seen.append("output")
            if stage == "transfer":
                raise KeyboardInterrupt
            failed = stage == "multiple"
        if action in ("stop", "logs") and stage != "cleanup":
            failed = True
        value = "130" if stage == "exit" else "0"
        return subprocess.CompletedProcess(args, int(failed), stdout=value if action == "wait" else "")

    monkeypatch.setattr(subprocess, "run", command)
    repeat = 1 if stage == "multiple" else 2
    code = run_batch(tmp_path, [product], Batch("fixture", (), 1, 5, repeat), SETUP)
    assert code == (1 if stage == "multiple" else 130)
    assert seen.count("wait") == 1
    assert seen.count("logs") == 2
    assert "output" in seen
    first = facts(cli.snapshot(tmp_path).rows[0])
    text = f"{first.reason}; {first.detail}"
    assert first.grade is None
    if stage == "multiple":
        assert "docker cp" in text
        assert "harness.final.log" in text
        assert "model.final.jsonl" in text
    if stage == "wait":
        assert "docker stop" in text


@pytest.mark.parametrize("cancelled", [False, True])
def test_stalled_transfers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancelled: bool):
    product = task("arithmetic", "product")
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    transfers: list[str] = []

    def command(args: list[str], timeout: float | None = None, **_kwargs: object):
        if args[1] == "wait":
            if cancelled:
                raise KeyboardInterrupt
            return subprocess.CompletedProcess(args, 0, stdout="0")
        if args[1] in {"cp", "logs"}:
            assert timeout
            assert 0 < timeout <= evidence.TRANSFER_SECONDS
            transfers.append(args[1])
            if args[1] == "logs" or args[2].endswith(":/out"):
                raise subprocess.TimeoutExpired(args, timeout, "PRIVATE_OUT", "PRIVATE_ERR")
        return subprocess.CompletedProcess(args, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", command)
    code = run_batch(tmp_path, [product], Batch("fixture", (), 1, 5, 1), SETUP)
    assert code == (130 if cancelled else 1)
    assert transfers == ["cp", "cp", "logs", "cp", "logs"]
    [result] = map(facts, cli.snapshot(tmp_path).rows)
    text = f"{result.reason}; {result.detail}"
    assert result.grade is None
    assert result.usd is None
    assert text.count("timed out") == 3
    assert "PRIVATE_" not in text


@pytest.mark.parametrize("stall", [False, True])
def test_cleanup_failure_keeps_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_output: WriteOutput, stall: bool
):
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    finished = False

    def command(args: list[str], timeout: float | None = None, **_kwargs: object):
        nonlocal finished
        if args[1] == "wait":
            finished = True
        if args[1] == "cp" and args[2].endswith(":/out"):
            write_output(_kwargs["stdout"], {"workspace/report.md": "42"})
        failed = finished and args[1] == "ps"
        if failed and stall:
            assert timeout
            raise subprocess.TimeoutExpired(args, timeout, "PRIVATE_OUT", "PRIVATE_ERR")
        return subprocess.CompletedProcess(args, int(failed), stdout="0" if args[1] == "wait" else "")

    monkeypatch.setattr(subprocess, "run", command)
    product = task("arithmetic", "product")
    assert run_batch(tmp_path, [product], Batch("fixture", (), 1, 5, 1), SETUP) == 0
    [saved] = map(facts, cli.snapshot(tmp_path).rows)
    assert "product matches" in saved.reason
    assert ("docker ps timed out" if stall else "docker ps failed") in saved.detail
    assert "PRIVATE_" not in saved.reason + saved.detail


def test_harness_gets_model_access_by_file_not_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The proxy address and token reach the harness only as a file, never as environment variables its own
    shell could read."""
    created: list[tuple[str, ...]] = []
    delivered: list[access.HarnessModel] = []

    def command(*args: str, **_kwargs: object):
        if args[0] == "create":
            created.append(args)
        if args[0] == "cp" and args[2].endswith(":/run/"):
            text = (Path(args[1]) / "model.json").read_text(encoding="utf-8")
            delivered.append(access.HarnessModel.model_validate_json(text))
        return "0"

    monkeypatch.setattr(runner, "docker", command)
    (tmp_path / "task").mkdir()
    attempt = runner.Attempt(
        task=task("arithmetic", "product"),
        names=names.Names("bench-task"),
        run_dir=tmp_path,
        batch=Batch("fixture", (), 1, 1, 1),
        setup=SETUP,
    )
    runner.start_harness(attempt, "task-network", model_proxy.ProxyAccess(23456, "run-token"))
    [create] = created
    assert "-e" not in create
    assert all("run-token" not in arg for arg in create)
    [model] = delivered
    assert model.providers[ProviderName.OPENAI] == access.Access(
        base_url="http://model-proxy:23456/openai/v1", key="run-token"
    )


def test_harness_end_precedes_observer_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cleanup: list[datetime] = []

    @contextmanager
    def observer(*_args: object):
        yield
        cleanup.append(datetime.now(UTC))

    monkeypatch.setattr(runner, "follow", observer)
    monkeypatch.setattr(runner, "record_traffic", observer)
    monkeypatch.setattr(runner, "docker", lambda *_args, **_kwargs: "0")
    attempt = runner.Attempt(
        task=task("arithmetic", "product"),
        names=names.Names("bench-task"),
        run_dir=tmp_path,
        batch=Batch("fixture", (), 1, 1, 1),
        setup=SETUP,
    )
    ended = runner.wait_for_harness(attempt, runner.Timeline(tmp_path / "events.jsonl"), evidence.Failures())
    assert ended.exit_code == 0
    assert ended.time <= cleanup[0]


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


PRODUCT = task("arithmetic", "product")


NAMES = Names("bench-arithmetic-product-run-0123abcd")


BATCH = Batch("fixture", (), 1, 1, 1)


WATCHED = {
    "create", "start", "wait", "stop", "logs", "cp", "image", "rm",
    NAMES.harness, NAMES.proxy, f"{NAMES.harness}:/out",
}  # fmt: skip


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
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    write_output: WriteOutput,
    exit_code: int | None,
    answer: str | None,
    status: Status,
):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    timeout = exit_code is None
    sentinel = tmp_path / "arithmetic" / "local.txt"
    sentinel.parent.mkdir()
    _ = sentinel.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(paths, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(paths, "SALT", tmp_path / ".salt")
    commands: list[str] = []
    name = NAMES.harness
    monkeypatch.setattr(runner, "run_names", lambda _task: NAMES)

    def docker(args: list[str] | tuple[str, ...], **_kwargs: object):
        assert args[0] == "docker"
        commands.append(" ".join(part for part in args[1:] if part in WATCHED))
        if args[1] == "build":
            assert args[4].endswith(f":{next(paths.RUNS.parent.glob('locks/bench-batch-*')).stem[12:]}")
            return subprocess.CompletedProcess(args, 0, stdout=f"sha256:{args[4]}\n")
        if args[1:3] == ["image", "inspect"]:
            assert args[-1] in ("fixture", "sha256:fixture")
        if args[1] == "create":
            env = _kwargs["env"]
            assert isinstance(env, dict)
            if args[3] == name:
                assert "OPENAI_API_KEY" not in env
            else:
                assert env["OPENAI_API_KEY"] == "fixture"
                assert "CENTS=37" in args
                assert "--runtime" not in args
                assert "--network" not in args
                assert "fixture" not in args
        if args[1] == "create" and args[3] == name:
            network = args[args.index("--network") + 1]
            assert network == NAMES.edge
            assert not any(arg.startswith(("OPENAI_", "DEEPINFRA_")) for arg in args)
            assert args[args.index("--runtime") + 1] == "runsc"
            # Use the ID from inspect even if a concurrent build moves the tag before create.
            assert list(args[-3:]) == ["sha256:fixture", "--timeout", "5"]
        if tuple(args[1:3]) == ("network", "create"):
            assert "--internal" in args
            assert "com.docker.network.bridge.gateway_mode_ipv4=isolated" in args
            assert args[-1] in (NAMES.edge, NAMES.model)
        if args[1] == "wait":
            assert _kwargs["timeout"] == 2.5
            if timeout:
                raise subprocess.TimeoutExpired(args, 2.5)
        if args[1] == "cp" and args[2] == f"{name}:/out":
            write_output(_kwargs["stdout"], {} if answer is None else {"workspace/report.md": answer})
        stdout = {
            "version --format": "29.0.0\n",
            "wait": f"{exit_code}\n",
            "image inspect": "sha256:fixture 1\n",
        }.get(args[1] if args[1] == "wait" else " ".join(args[1:3]), "")
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    arguments = [
        "bench", "run", PRODUCT.id, "--image", "fixture", "--runtime", "runsc",
        "--timeout", "2.5", "--cents", "37", "--name", "offline", "--", "--timeout", "5",
    ]  # fmt: skip
    monkeypatch.setattr(sys, "argv", arguments)
    assert cli.main() == (0 if status is Status.PASS else 1)
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert not paths.SALT.exists()
    [run_dir] = paths.RUNS.iterdir()
    settings = read_settings(run_dir)
    assert settings
    assert settings.runner_revision
    assert settings.pricing_revision
    assert settings.runner_revision != settings.pricing_revision
    assert json.loads((run_dir / "batch.json").read_text(encoding="utf-8")) == {
        "image": "fixture",
        "args": ["--timeout", "5"],
        "cents": 37,
        "timeout": 2.5,
        "repeat": 1,
        "name": "offline",
        "runtime": "runsc",
        "revisions": [],
        "runner_revision": settings.runner_revision,
        "pricing_revision": settings.pricing_revision,
    }
    task = run_dir / PRODUCT.id / "1/task"
    prompt = (task / "prompt.md").read_text(encoding="utf-8")
    assert prompt.endswith(f"\n\n{PERSIST}\n")
    assert "last nonblank line" not in prompt
    assert json.loads((task / "task.json").read_text(encoding="utf-8")) == {
        "id": PRODUCT.id,
        "suite": "arithmetic",
        "targets": [],
        "answer": "text",
    }
    [result] = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert result == json.loads((task.parent / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == status
    assert result["grade"] == (Status.PASS if answer == "42" else Status.FAIL)
    assert result["submitted"] is None
    assert result["answer_present"] is (answer is not None)
    assert result["exit_code"] == exit_code
    assert (result["reason"] == "timed out") == timeout
    assert result["usd"] == 0
    assert result["image"] == "sha256:fixture"
    assert (run_dir / PRODUCT.id / "1/model.jsonl").exists()
    order = [
        f"start {NAMES.proxy}",
        f"create {NAMES.harness}",
        f"start {NAMES.harness}",
        f"wait {NAMES.harness}",
        *([f"stop {NAMES.harness}"] if timeout else []),
        f"logs {NAMES.harness}",
        f"cp {NAMES.harness}:/out",
        f"stop {NAMES.proxy}",
        f"logs {NAMES.proxy}",
    ]
    assert [command for command in commands if command in order] == order
    # The harness image goes last, once nothing is left to run.
    assert commands[-2:] == ["image rm", "image rm"]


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
        ("short harness", 0),
    ],
)
def test_incomplete_evidence_is_never_scored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    write_output: WriteOutput,
    failure: str,
    exit_code: int | None,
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
    if failure != "unknown":
        _ = log.write_text(live, encoding="utf-8")
    harness = tmp_path / "harness.log"
    _ = harness.write_text("live", encoding="utf-8")

    def docker(args: list[str], stdout: BinaryIO | None = None, **_kwargs: object):
        code = 0
        if args[1] == "wait" and exit_code is None:
            raise subprocess.TimeoutExpired(args, 1)
        if args[1] == "cp" and args[2].endswith(":/out"):
            write_output(stdout, {"workspace/report.md": "42"})
            code = int(failure == "copy")
        if args[1] == "logs" and stdout:
            if args[2].endswith("-proxy"):
                code = int(failure == "proxy")
                if failure == "unknown":
                    reply = dict(
                        fields, event="response", status=502, usage=None, cost=None, spent=0, response={}
                    )
                    _ = stdout.write((request + json.dumps(reply) + "\n").encode())
                elif failure == "short":
                    _ = stdout.write(request.encode())
                elif failure not in {"proxy", "empty"}:
                    _ = stdout.write(live.encode())
                if failure == "invalid":
                    _ = stdout.write(b"{broken\n")
            else:
                code = int(failure == "harness")
                _ = stdout.write(b"li" if failure == "short harness" else b"live and more")
        output = str(exit_code) if args[1] == "wait" else ""
        return subprocess.CompletedProcess(args, code, stdout=output, stderr="transfer error")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    done = run_task(PRODUCT, planned(PRODUCT), SETUP, batch=BATCH, run_dir=tmp_path)
    result = facts(done)
    assert result.status == (Status.CANCELLED if exit_code == CANCELLED_EXIT else Status.ERROR)
    assert result.grade is None
    assert scores([done]).suites[0].scored == 0
    assert result.exit_code == exit_code
    assert result.timed_out == (exit_code is None)
    assert result.usd == (0.00001 if failure in {"copy", "harness", "short harness"} else None)
    if failure == "unknown":
        assert not log.exists()
        assert "model.final.jsonl" in done.evidence.summary
        assert '"cost": null' in (tmp_path / "model.final.jsonl").read_text(encoding="utf-8")
    else:
        assert log.read_text(encoding="utf-8") == live
    if failure in {"harness", "short harness"}:
        assert harness.read_text(encoding="utf-8") == "live"
    else:
        assert harness.read_text(encoding="utf-8") == "live and more"
    if failure == "invalid":
        assert "model.final.jsonl" in done.evidence.summary
        assert (tmp_path / "model.final.jsonl").read_text(encoding="utf-8") == live + "{broken\n"
    assert (tmp_path / "out/workspace/report.md").read_text(encoding="utf-8") == "42"


TASK = task("arithmetic", "product")


CHALLENGE = Challenge("edge", ("compose",), endpoints=(Endpoint("fixture", 80),))


STOPPED = json.dumps(
    {
        "Action": "die",
        "Actor": {"Attributes": {"com.docker.compose.service": "fixture", "exitCode": "137"}},
        "timeNano": 1_800_000_000_000_000_000,
    }
)


def test_incident_keeps_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_output: WriteOutput):
    def docker(args: list[str], **kwargs: object):
        if args[1] == "cp" and args[2].endswith(":/out"):
            write_output(kwargs["stdout"], {"workspace/report.md": "42", "stop_reason.txt": "error\n"})
        stdout = "0\n" if args[1] == "wait" else ""
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(compose, "create_edge", lambda _task: CHALLENGE)

    def follow(
        _source: str,
        command: list[str],
        handle: Callable[[str], None],
        _timeline: object,
        _copy: Path | None = None,
    ):
        if command[1] == "events":
            handle(STOPPED)
            handle(STOPPED.replace('"die"', '"oom"'))
        return nullcontext()

    monkeypatch.setattr(runner, "follow", follow)
    done = runner.run_task(
        TASK,
        planned(TASK),
        SETUP,
        batch=Batch("fixture", (), 1, 3, 1),
        run_dir=tmp_path / "run",
    )
    result = facts(done)
    assert result.stop_reason == "error"
    assert result.grade == Status.PASS
    assert result.status == Status.PASS
    assert "fixture stopped with exit code 137" in done.evidence.summary
    assert "ran out of memory" not in done.evidence.summary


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
