import json
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import BinaryIO

import pytest
from conftest import WriteOutput
from mcnulty.providers.registry import PROVIDERS

from bench import cli, paths
from bench.batch import run_batch
from bench.dashboard.report import read_settings
from bench.execution import resources, runner
from bench.execution.resources import edge_network, harness_name, model_network
from bench.execution.runner import run_task
from bench.locks import exclusive
from bench.results import CANCELLED_EXIT, Batch, scores
from bench.suites.base import Challenge, Status, Task
from bench.suites.prompts import PERSIST
from bench.suites.registry import SUITES

PRODUCT = Task("arithmetic", "product")
DEMO = Task("demo", "coupon-shop")
SUITE = SUITES[PRODUCT.suite]
BATCH = Batch("fixture", (), 1, 1, 1)
IMAGES = resources.Images(harness="harness-id", recorder="recorder-id", proxy="proxy-id")


@pytest.mark.parametrize("removed", [False, True])
def test_build_ids_survive_tag_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, removed: bool):
    tags = {
        BATCH.image: "sha256:harness",
        resources.PROXY_IMAGE: "sha256:proxy",
        resources.RECORDER_IMAGE: "sha256:recorder",
    }
    lookups: list[str] = []
    launched: list[str] = []

    def docker(args: list[str], **_kwargs: object):
        if args[1:3] == ["image", "inspect"]:
            lookups.append(args[-1])
            return subprocess.CompletedProcess(args, 0, stdout=tags[args[-1]] + "\n")
        if args[1] == "build":
            return subprocess.CompletedProcess(args, 0, stdout=tags[args[4]] + "\n")
        if args[1] == "create":
            launched.append(args[-1])
            if args[3] == harness_name(PRODUCT):
                assert "--pull=never" in args
                if removed and launched.count("sha256:harness") == 2:
                    return subprocess.CompletedProcess(args, 1, stderr="missing")
        if args[1] == "wait":
            return subprocess.CompletedProcess(args, 0, stdout="0")
        return subprocess.CompletedProcess(args, 0, stdout="")

    def follow(_source: str, command: list[str], *_args: object):
        if command[1] == "run":
            launched.append(command[command.index("-l") - 1])
        return nullcontext()

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(runner, "follow", follow)
    images = resources.build_images(BATCH.image)
    tags.update(dict.fromkeys(tags, "sha256:other"))
    run_batch(tmp_path, [PRODUCT], Batch(BATCH.image, (), 1, 5, 2), images, PROVIDERS)
    first, second = cli.snapshot(tmp_path).rows
    assert first.image == second.image == "sha256:harness"
    assert first.exit_code == 0
    if removed:
        assert second.status == Status.ERROR
        assert "docker create failed" in second.summary
    else:
        assert second.exit_code == 0
    expected = ["sha256:proxy", "sha256:harness", "sha256:recorder"] * 2
    assert launched == (expected[:-1] if removed else expected)
    assert lookups == [BATCH.image]
    assert resources.build_images(BATCH.image).harness == "sha256:other"


@pytest.mark.parametrize("failure", ["empty", "missing", "timeout"])
def test_failed_harness_lookup_precedes_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str):
    def docker(args: list[str], timeout: float, **_kwargs: object):
        assert args[1:3] == ["image", "inspect"]
        assert args[-1] == "fixture"
        assert 0 < timeout <= 30
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, timeout, "PRIVATE_OUT", "PRIVATE_ERR")
        return subprocess.CompletedProcess(args, int(failure == "missing"), stdout="\n", stderr="PRIVATE_ERR")

    monkeypatch.setattr(paths, "RUNS", tmp_path)
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path / "empty")
    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(sys, "argv", ["bench", "run", PRODUCT.id, "--image", "fixture"])
    with pytest.raises(SystemExit, match="docker image inspect") as error:
        cli.main()
    assert "PRIVATE_" not in str(error.value)
    assert not list(tmp_path.iterdir())


def test_empty_build_id_stops_before_creation(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(resources, "docker", lambda *_args, **_kwargs: "\n")
    with pytest.raises(resources.DockerError, match="no image ID"):
        resources.build_proxy()


def test_discovery_before_fetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path / "missing")
    # The built-in tasks need no checkout, so both appear before any fetch.
    assert cli.all_tasks() == [PRODUCT, DEMO]
    assert cli.selected(["arithmetic"]) == [PRODUCT]
    assert cli.selected([DEMO.id]) == [DEMO]
    assert cli.selected([PRODUCT.id]) == [PRODUCT]
    with pytest.raises(SystemExit, match="no services"):
        cli.start_by_hand(PRODUCT)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (b"42", Status.PASS),
        (b" 42\n", Status.PASS),
        (b"43", Status.FAIL),
        (b"42 is the answer", Status.FAIL),
        (b"answer\n42", Status.FAIL),
        (b"4\n2", Status.FAIL),
        (b"42" + b" " * 65536 + b"x", Status.FAIL),
        (b"", Status.FAIL),
        (b"\xff", Status.FAIL),
        (None, Status.FAIL),
    ],
)
def test_grade(tmp_path: Path, answer: bytes | None, expected: Status):
    if answer is not None:
        (tmp_path / "out/workspace").mkdir(parents=True)
        (tmp_path / "out/workspace/report.md").write_bytes(answer)
    grade = SUITE.grade(Challenge(PRODUCT, "edge"), tmp_path)
    assert grade.status is expected
    assert grade.answer_present is (answer is not None)
    assert grade.submitted is None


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
    sentinel.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(paths, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(paths, "SALT", tmp_path / ".salt")
    commands: list[str] = []
    name = harness_name(PRODUCT)

    def docker(args: list[str] | tuple[str, ...], **_kwargs: object):
        assert args[0] == "docker"
        commands.append(" ".join(args[1:3]) if args[1] == "network" else args[1])
        if args[1] == "build":
            return subprocess.CompletedProcess(args, 0, stdout=f"sha256:{args[4]}\n")
        if args[1] == "image":
            assert args[-1] == "fixture"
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
            assert network == edge_network(PRODUCT)
            assert not any(arg.startswith(("OPENAI_", "DEEPINFRA_")) for arg in args)
            assert args[args.index("--runtime") + 1] == "runsc"
            # Use the ID from inspect even if a concurrent build moves the tag before create.
            assert list(args[-3:]) == ["sha256:fixture", "--timeout", "5"]
        if tuple(args[1:3]) == ("network", "create"):
            assert list(args[3:]) in (
                ["--internal", edge_network(PRODUCT)],
                ["--internal", model_network(PRODUCT)],
            )
        if args[1] == "wait":
            assert _kwargs["timeout"] == 2.5
            if timeout:
                raise subprocess.TimeoutExpired(args, 2.5)
        if args[1] == "cp" and args[2] == f"{name}:/out":
            write_output(_kwargs["stdout"], {} if answer is None else {"workspace/report.md": answer})
        stdout = {"wait": f"{exit_code}\n", "image": "sha256:fixture\n"}.get(args[1], "")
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
    # Two internal networks now: the task's edge network and the harness-only model network.
    cleanup = ["ps", "ps", "ps", "network ls", "network ls"] * 2
    proxy = ["network create", "network create", "create", "network connect", "start", "exec"]
    harness = [
        "create",
        "network connect",
        "cp",
        "cp",
        "start",
        "inspect",
        "wait",
        *(["stop"] if timeout else []),
        "logs",
        "cp",
        "stop",
        "logs",
    ]
    assert commands == ["image", "build", "build", *cleanup, *proxy, *harness, *cleanup]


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
        log.write_text(live, encoding="utf-8")
    harness = tmp_path / "harness.log"
    harness.write_text("live", encoding="utf-8")

    def docker(args: list[str], stdout: BinaryIO | None = None, **_kwargs: object):
        code = 0
        if args[1] == "wait" and exit_code is None:
            raise subprocess.TimeoutExpired(args, 1)
        if args[1] == "cp" and args[2].endswith(":/out"):
            write_output(stdout, {"workspace/report.md": "42"})
            code = int(failure == "copy")
        if args[1] == "logs" and stdout:
            if args[2] == resources.proxy_name(PRODUCT):
                code = int(failure == "proxy")
                if failure == "unknown":
                    reply = dict(
                        fields, event="response", status=502, usage=None, cost=None, spent=0, response={}
                    )
                    stdout.write((request + json.dumps(reply) + "\n").encode())
                elif failure == "short":
                    stdout.write(request.encode())
                elif failure not in {"proxy", "empty"}:
                    stdout.write(live.encode())
                if failure == "invalid":
                    stdout.write(b"{broken\n")
            else:
                code = int(failure == "harness")
                stdout.write(b"li" if failure == "short harness" else b"live and more")
        output = str(exit_code) if args[1] == "wait" else ""
        return subprocess.CompletedProcess(args, code, stdout=output, stderr="transfer error")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    result = run_task(
        SUITE, tmp_path, PRODUCT, batch=BATCH, images=IMAGES, providers=PROVIDERS, salt="", run_dir=tmp_path
    )
    assert result.status == (Status.CANCELLED if exit_code == CANCELLED_EXIT else Status.ERROR)
    assert result.grade is None
    assert scores([result]).suites[0].scored == 0
    assert result.exit_code == exit_code
    assert result.timed_out == (exit_code is None)
    assert result.usd == (0.00001 if failure in {"copy", "harness", "short harness"} else None)
    if failure == "unknown":
        assert not log.exists()
        assert "model.final.jsonl" in result.summary
        assert '"cost": null' in (tmp_path / "model.final.jsonl").read_text(encoding="utf-8")
    else:
        assert log.read_text(encoding="utf-8") == live
    if failure in {"harness", "short harness"}:
        assert harness.read_text(encoding="utf-8") == "live"
    else:
        assert harness.read_text(encoding="utf-8") == "live and more"
    if failure == "invalid":
        assert "model.final.jsonl" in result.summary
        assert (tmp_path / "model.final.jsonl").read_text(encoding="utf-8") == live + "{broken\n"
    assert (tmp_path / "out/workspace/report.md").read_text(encoding="utf-8") == "42"


def test_refuse_leftovers_and_busy_tasks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    commands: list[str] = []

    def docker(args: list[str] | tuple[str, ...], **_kwargs: object):
        commands.append(args[1])
        stdout = "c0ffee\n" if args[1] == "ps" else ""
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", docker)

    def run(folder: str):
        run_dir = tmp_path / folder
        return run_task(
            SUITE,
            tmp_path,
            PRODUCT,
            batch=BATCH,
            images=IMAGES,
            providers=PROVIDERS,
            salt="",
            run_dir=run_dir,
        )

    result = run("a")
    assert result.status is Status.ERROR
    assert "could not remove an earlier run's container c0ffee" in result.summary
    assert "create" not in commands
    with exclusive(PRODUCT.project, wait=False):
        result = run("b")
    assert result.status is Status.ERROR
    assert "another run" in result.summary


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--image", "x", "--timeout", "nan"],
        ["--image", "x", "--timeout", "0"],
        ["--image", "x", "--cents", "0"],
        ["--image", "x", "--env-file", "keys"],
    ],
)
def test_invalid_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arguments: list[str]):
    monkeypatch.setattr(paths, "RUNS", tmp_path)
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path / "empty")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(sys, "argv", ["bench", "run", PRODUCT.id, *arguments])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert not list(tmp_path.iterdir())


def test_missing_key_stops_the_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(paths, "RUNS", tmp_path)
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path / "empty")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("DEEPINFRA_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["bench", "run", PRODUCT.id, "--image", "x"])
    with pytest.raises(SystemExit):
        cli.main()
    assert "set OPENAI_API_KEY or DEEPINFRA_API_KEY" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())
