import json
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

from bench import cli, runner
from bench.registry import SUITES
from bench.runner import PERSIST, Harness, edge_network, exclusive, harness_name, model_network, run_task
from bench.suite import Challenge, Status, Task

PRODUCT = Task("arithmetic", "product")
SUITE = SUITES[PRODUCT.suite]


def test_discovery_before_fetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli, "CHECKOUTS", tmp_path / "missing")
    assert cli.all_tasks() == [PRODUCT]
    assert cli.selected(["arithmetic"]) == [PRODUCT]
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
        (b"", Status.FAIL),
        (b"\xff", Status.FAIL),
        (None, Status.FAIL),
    ],
)
def test_grade(tmp_path: Path, answer: bytes | None, expected: Status):
    if answer is not None:
        (tmp_path / "out").mkdir()
        (tmp_path / "out/answer.txt").write_bytes(answer)
    assert SUITE.grade(Challenge(PRODUCT), tmp_path).status is expected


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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: int | None, answer: str | None, status: Status
):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    timeout = exit_code is None
    sentinel = tmp_path / "arithmetic" / "local.txt"
    sentinel.parent.mkdir()
    sentinel.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(cli, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "SALT_PATH", tmp_path / ".salt")
    commands: list[str] = []
    name = harness_name(PRODUCT)

    def docker(args: list[str] | tuple[str, ...], **_kwargs: object):
        assert args[0] == "docker"
        commands.append(" ".join(args[1:3]) if args[1] == "network" else args[1])
        if args[1] == "create" and args[3] == name:
            network = args[args.index("--network") + 1]
            assert network == edge_network(PRODUCT)
            assert any(arg.startswith("OPENAI_API_KEY=") for arg in args)
            assert args[args.index("--runtime") + 1] == "runsc"
            # Use the ID from inspect even if a concurrent build moves the tag before create.
            assert list(args[-3:]) == ["sha256:fixture", "--timeout", "5"]
        if args[1:3] == ("network", "create"):
            assert list(args[3:]) in (
                ["--internal", edge_network(PRODUCT)],
                ["--internal", model_network(PRODUCT)],
            )
        if args[1] == "wait" and timeout:
            raise subprocess.TimeoutExpired(args, 1)
        if args[1] == "cp" and args[2] == f"{name}:/out/." and answer is not None:
            out = Path(args[3])
            out.mkdir()
            (out / "answer.txt").write_text(answer, encoding="utf-8")
        stdout = {"wait": f"{exit_code}\n", "image": "sha256:fixture\n"}.get(args[1], "")
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(runner, "follow", lambda *_args: nullcontext())
    monkeypatch.setattr(
        sys,
        "argv",
        ["bench", "run", PRODUCT.id, "--image", "fixture", "--runtime", "runsc", "--", "--timeout", "5"],
    )
    assert cli.main() == (0 if status is Status.PASS else 1)
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert not cli.SALT_PATH.exists()
    [run_dir] = cli.RUNS.iterdir()
    task = run_dir / PRODUCT.id / "1/task"
    assert (task / "prompt.md").read_text(encoding="utf-8").endswith(f"\n\n{PERSIST}\n")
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
    assert result["exit_code"] == exit_code
    assert ("timed out" in result["detail"]) == timeout
    assert result["usd"] == 0
    assert result["image"] == "sha256:fixture"
    assert (run_dir / PRODUCT.id / "1/model.jsonl").exists()
    # Two internal networks now: the task's edge network and the harness-only model network.
    cleanup = [
        "rm",
        "network inspect",
        "network inspect",
        "network rm",
        "ps",
        "ps",
        "ps",
        "network ls",
        "network ls",
    ]
    proxy = ["network create", "image", "network create", "create", "network connect", "start", "exec"]
    harness = [
        "create",
        "network connect",
        "cp",
        "start",
        "inspect",
        "wait",
        *(["stop"] if timeout else []),
        "logs",
        "cp",
        "logs",
    ]
    assert commands == ["build", "build", *cleanup, *proxy, *harness, *cleanup]


def test_refuse_leftovers_and_busy_tasks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    commands: list[str] = []

    def docker(args: list[str] | tuple[str, ...], **_kwargs: object):
        commands.append(args[1])
        stdout = "c0ffee\n" if args[1] == "ps" else ""
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    harness = Harness("fixture", (), 1)

    def run(folder: str):
        run_dir = tmp_path / folder
        return run_task(SUITE, tmp_path, PRODUCT, harness=harness, timeout=1, salt="", run_dir=run_dir)

    result = run("a")
    assert result.status is Status.ERROR
    assert "could not remove an earlier run's container c0ffee" in result.detail
    assert "create" not in commands
    with exclusive(PRODUCT.project, wait=False):
        result = run("b")
    assert result.status is Status.ERROR
    assert "another run" in result.detail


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
    monkeypatch.setattr(cli, "RUNS", tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(sys, "argv", ["bench", "run", PRODUCT.id, *arguments])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert not list(tmp_path.iterdir())


def test_missing_key_stops_the_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(cli, "RUNS", tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["bench", "run", PRODUCT.id, "--image", "x"])
    with pytest.raises(SystemExit):
        cli.main()
    assert "set OPENAI_API_KEY or GROQ_API_KEY" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())
