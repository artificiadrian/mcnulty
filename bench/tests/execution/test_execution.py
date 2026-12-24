import os
import subprocess
from compression import zstd
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import WriteOutput
from mcnulty.providers import access
from mcnulty.providers.base import ProviderName
from mcnulty.providers.registry import PROVIDERS
from saved import facts
from tasks import SETUP, suite, task

from bench import cli, manual, paths
from bench.archive import packed
from bench.attempts import Completed, Crashed, Ending, TimedOut
from bench.batch import run_batch
from bench.checkouts import GIT_SECONDS
from bench.dashboard.library import Library
from bench.execution import evidence, resources, runner
from bench.proxy.records import DIAGNOSTICS_PREFIX, ProxyDiagnostics
from bench.results import Batch
from bench.suites.base import Challenge, Failed, Grade, Status
from bench.suites.grading import TargetState


@pytest.mark.parametrize("stage", ["proxy", "harness", "build", "timeout"])
def test_private_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, stage: str
):
    product = task("xbow", "sample") if stage == "build" else task("arithmetic", "product")
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(paths, "SALT", tmp_path / ".salt")
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    monkeypatch.setattr(resources.secrets, "token_urlsafe", lambda _: "PRIVATE_TOKEN")
    monkeypatch.setattr(resources, "flag_for", lambda *_args: "PRIVATE_FLAG")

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
    removed: list[resources.Names] = []

    def command(args: list[str], **kwargs: object):
        if args[1] == "cp" and args[2].endswith(":/out"):
            write_output(kwargs["stdout"], {})
        failed = stage == "proxy" and args[1] == "create"
        value = "0" if args[1] == "wait" else ""
        return subprocess.CompletedProcess(args, int(failed), stdout=value)

    def grade(*_args: object):
        raise ValueError("PRIVATE_GRADE")

    def cleanup(names: resources.Names):
        with pytest.raises(cli.BusyError), runner.exclusive(names.project, wait=False):
            pytest.fail("cleanup must hold the run's lock")
        removed.append(names)
        return ["resource"]

    monkeypatch.setattr(subprocess, "run", command)
    product = replace(
        task("arithmetic", "product"), suite=replace(suite("arithmetic"), grading=TargetState(grade))
    )
    monkeypatch.setattr(runner, "down", cleanup)
    done = runner.run_task(product, SETUP, batch=Batch("fixture", (), 1, 5, 1), run_dir=tmp_path)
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
    cleaned: list[resources.Names] = []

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

    def cleanup(names: resources.Names):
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


@pytest.mark.parametrize("failure", ["ps", "status", "image", "dirty", "clean", "inspect", "rm"])
def test_inventory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str):
    sample = task("xbow", "sample", root=tmp_path)
    commands: list[list[str]] = []

    def command(args: list[str], timeout: float | None = None, **_kwargs: object):
        assert timeout
        assert 0 < timeout <= (GIT_SECONDS if args[0] == "git" else resources.CLEANUP_SECONDS)
        args = list(args)
        commands.append(args)
        if failure in ("inspect", "rm") and failure in args:
            raise subprocess.TimeoutExpired(args, timeout, "PRIVATE_OUT", "PRIVATE_ERR")
        failed = failure in ("ps", "status") and failure in args
        output = ""
        if failure in ("inspect", "rm") and args[1:3] == ["network", "ls"]:
            output = "owned"
        if failure == "image" and args[1:3] == ["image", "ls"]:
            output = "owned"
        if failure == "dirty" and "status" in args:
            output = " M sample/file\0"
        return subprocess.CompletedProcess(args, int(failed), stdout=output, stderr="private")

    monkeypatch.setattr(subprocess, "run", command)
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: [sample])
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr("sys.argv", ["bench", "down", sample.id])
    if failure in ("clean", "dirty", "status"):
        # The state of the checkout matters to `bench down` alone.
        resources.start_clean(resources.Names(sample.project))
    else:
        with pytest.raises(RuntimeError) as caught:
            resources.start_clean(resources.Names(sample.project))
        if failure in ("inspect", "rm"):
            assert "timed out" in str(caught.value)
            assert "PRIVATE_" not in str(caught.value)
    assert cli.main() == int(failure != "clean")
    if failure == "image":
        assert ["docker", "image", "rm", "-f", "owned"] in commands
    assert all("private" not in args for args in commands)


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


def test_salt_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / ".salt"
    barrier = Barrier(2, timeout=5)
    generate = resources.secrets.token_hex

    def together(size: int):
        _ = barrier.wait()
        return generate(size)

    monkeypatch.setattr(resources.secrets, "token_hex", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(resources.read_salt, [path, path])
    assert first == second == resources.read_salt(path)
    assert len(first) == 32
    assert path.stat().st_mode & 0o077 == 0


def test_invalid_or_interrupted_salt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / ".salt"

    def interrupt(*_args: object):
        raise KeyboardInterrupt

    monkeypatch.setattr(resources.secrets, "token_hex", interrupt)
    with pytest.raises(KeyboardInterrupt):
        _ = resources.read_salt(path)
    assert not path.exists()
    for invalid in ("", "abc", "g" * 32):
        _ = path.write_text(invalid, encoding="utf-8")
        with pytest.raises(ValueError, match="salt"):
            _ = resources.read_salt(path)
        assert path.read_text(encoding="utf-8") == invalid


def test_manual_proxy_ownership(monkeypatch: pytest.MonkeyPatch):
    commands: list[list[str]] = []

    def command(args: list[str], **_kwargs: object):
        commands.append(list(args))
        if args[1] == "build":
            return subprocess.CompletedProcess(args, 0, stdout="sha256:manual")
        if args[1] == "create":
            return subprocess.CompletedProcess(args, 0, stdout=args[3] + "-id")
        if args[1] == "logs" and sum(c[1] == "logs" for c in commands) == 1:
            with pytest.raises(cli.BusyError):
                _ = manual.serve_proxy("first", 10, SETUP.models)
            assert manual.serve_proxy("other", 10, SETUP.models) == 0
        return subprocess.CompletedProcess(args, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", command)
    assert manual.serve_proxy("first", 10, SETUP.models) == 0
    assert [args[-1] for args in commands if args[1] == "rm"] == [
        "bench-proxy-other-id",
        "bench-proxy-first-id",
    ]


@pytest.mark.parametrize("stage", ["create", "existing", "remove", "cancel", "interrupt cleanup"])
def test_manual_proxy_cleanup(monkeypatch: pytest.MonkeyPatch, stage: str):
    removed: list[str] = []
    label = ""

    def command(args: list[str], timeout: float | None = None, **_kwargs: object):
        nonlocal label
        if args[1] == "build":
            assert timeout is None
            return subprocess.CompletedProcess(args, 0, stdout="sha256:manual")
        if args[1] == "create":
            label = args[args.index("--label") + 1]
            assert label.startswith("bench.proxy-owner=")
            if stage == "create":
                raise KeyboardInterrupt
            return subprocess.CompletedProcess(
                args, int(stage == "existing"), stdout="owned", stderr="PRIVATE"
            )
        if args[1] == "ps":
            assert args[2:] == ["-aq", "--no-trunc", "--filter", f"label={label}"]
            return subprocess.CompletedProcess(args, 0, stdout="" if stage == "existing" else "owned\n")
        if args[1] == "logs" and stage == "cancel":
            raise KeyboardInterrupt
        if args[1] == "rm":
            assert timeout
            assert 0 < timeout <= resources.CLEANUP_SECONDS
            removed.extend(args[3:])
            if stage == "interrupt cleanup":
                raise KeyboardInterrupt
            return subprocess.CompletedProcess(args, int(stage != "create"), stderr="PRIVATE")
        return subprocess.CompletedProcess(args, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", command)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr("sys.argv", ["bench", "proxy", "--network", "scope"])
    if stage == "create":
        assert cli.main() == 0
    else:
        message = {"existing": "docker create failed", "interrupt cleanup": "cleanup interrupted"}
        with pytest.raises(SystemExit, match=message.get(stage, "docker rm failed")) as error:
            _ = cli.main()
        assert "PRIVATE" not in str(error.value)
    assert removed == ([] if stage == "existing" else ["owned"])


def test_manual_up_rolls_back_on_prompt_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sample = task("xbow", "sample", root=tmp_path)
    removed: list[resources.Names] = []
    monkeypatch.setattr(paths, "RUNS", tmp_path)
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(paths, "SALT", tmp_path / ".salt")
    monkeypatch.setattr(manual, "start_clean", lambda *_args: None)
    monkeypatch.setattr(manual, "read_blueprint", lambda *_args: None)
    monkeypatch.setattr(manual, "up", lambda *_args: Challenge("edge"))
    monkeypatch.setattr(manual, "down", removed.append)
    with pytest.raises(FileNotFoundError):
        manual.start_by_hand(sample, tmp_path, "salt")
    assert removed == [resources.Names(sample.project)]


def test_provider_keys_do_not_reach_compose(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sample = task("xbow", "sample", root=tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sensitive")
    monkeypatch.setenv("DEEPINFRA_API_KEY", "sensitive")
    models = resources.take_model_source(PROVIDERS, os.environ)
    assert models.settings == {"OPENAI_API_KEY": "sensitive", "DEEPINFRA_API_KEY": "sensitive"}
    assert "sensitive" not in repr(models)

    def command(args: list[str], env: dict[str, str], **_kwargs: object):
        assert "sensitive" not in env.values()
        return subprocess.CompletedProcess(args, 0, stdout='{"services": {}}')

    monkeypatch.setattr(subprocess, "run", command)
    names = resources.run_names(sample)
    challenge = resources.up(sample, names, resources.read_blueprint(sample, names, "salt"), tmp_path)
    assert "sensitive" not in challenge.env.values()
    with pytest.raises(RuntimeError, match="grader printed invalid JSON"):
        _ = suite("cvebench").grade(challenge, tmp_path)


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
    harness = runner.Harness(
        names=resources.Names("bench-task"),
        run_dir=tmp_path,
        image="harness-id",
        recorder="recorder-id",
        args=(),
        runtime=None,
        timeout=1,
        providers=PROVIDERS,
    )
    runner.start_harness(harness, "task-network", resources.ProxyAccess(23456, "run-token"))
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
    harness = runner.Harness(
        names=resources.Names("bench-task"),
        run_dir=tmp_path,
        image="id",
        recorder="recorder",
        args=(),
        runtime=None,
        timeout=1,
        providers=PROVIDERS,
    )
    ended = runner.wait_for_harness(harness, runner.Timeline(tmp_path / "events.jsonl"), evidence.Failures())
    assert ended.exit_code == 0
    assert ended.time <= cleanup[0]


def test_readiness_limits_each_probe(monkeypatch: pytest.MonkeyPatch):
    times = iter((0, 1, 2, 3))
    monkeypatch.setattr(resources, "monotonic", lambda: next(times))
    deadlines: list[float] = []

    def command(args: list[str], timeout: float | None = None, **_kwargs: object):
        assert timeout
        deadlines.append(timeout)
        if args[1] == "exec":
            raise subprocess.TimeoutExpired(args, timeout)
        assert args[1:] in (
            ["start", "owned"],
            ["network", "connect", "--alias", "model-proxy", "scope", "owned"],
        )
        return subprocess.CompletedProcess(args, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", command)
    with pytest.raises(RuntimeError, match="did not start"):
        resources.start_proxy("owned", "scope", 23456)
    assert deadlines == [resources.PROXY_READY_SECONDS - elapsed for elapsed in (1, 2, 3)]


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
