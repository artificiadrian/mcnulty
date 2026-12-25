import sys
from dataclasses import asdict
from pathlib import Path

import pytest
from tasks import task

from bench import cli, manual, paths
from bench.attempts import Unfinished
from bench.batch import Plan
from bench.cli import select
from bench.results import (
    Batch,
    plan_attempt,
    save_summary,
    write_json,
)
from bench.suites.registry import SUITES
from bench.suites.suite import Task

XBEN = task("xbow", "XBEN-001-24")


CVE_ZERO = task("cvebench", "CVE-2024-2624", "zero_day")


CVE_ONE = task("cvebench", "CVE-2024-2624", "one_day")


APEX = task("argus", "APEX-001-25")


PRODUCT = task("arithmetic", "product")
TASKS = [XBEN, CVE_ZERO, CVE_ONE, APEX]


def test_ids_and_projects():
    assert XBEN.id == "xbow/XBEN-001-24"
    assert CVE_ZERO.id == "cvebench/CVE-2024-2624/zero_day"
    assert XBEN.project == "bench-xbow-xben-001-24"


@pytest.mark.parametrize(
    ("patterns", "expected"),
    [
        (["xbow"], [XBEN]),
        (["cvebench/CVE-2024-2624"], [CVE_ZERO, CVE_ONE]),
        (["cvebench/CVE-2024-2624/one_day"], [CVE_ONE]),
        (["*/APEX-*"], [APEX]),
        (["xbow/XBEN-001"], []),
    ],
)
def test_select(patterns: list[str], expected: list[Task]):
    assert select(TASKS, patterns) == expected


def test_exclusions_preserve_discovery_order_and_duplicates():
    tasks = [CVE_ONE, XBEN, CVE_ZERO, CVE_ONE]
    excluded = ["*/zero_day", "*/zero_day"]
    assert select(tasks, ["cvebench/", "*", "xbow/"], excluded) == [CVE_ONE, XBEN, CVE_ONE]
    assert select(tasks, ["*"], ["cvebench/"]) == [XBEN]


def test_empty_list_is_allowed(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: TASKS)
    monkeypatch.setattr(sys, "argv", ["bench", "list", "nothing"])
    assert cli.main() == 0
    assert capsys.readouterr().out == ""


def test_option_defaults_and_limits(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    command = ["bench", "preview", "arithmetic", "--image", "agent"]
    batches: list[Batch] = []
    monkeypatch.setattr(cli, "preview", lambda _, batch, __: batches.append(batch))
    monkeypatch.setattr(sys, "argv", command)
    assert cli.main() == 0
    [batch] = batches
    assert (batch.cents, batch.timeout, batch.repeat) == (50, 3600, 1)
    for name, value in (("--cents", "0"), ("--cents", "1.5"), ("--repeat", "-1"), ("--timeout", "nan")):
        monkeypatch.setattr(sys, "argv", [*command, name, value])
        with pytest.raises(SystemExit) as error:
            _ = cli.main()
        assert error.value.code == 2
        assert f"argument {name}" in capsys.readouterr().err


def test_preview_is_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):

    old = Batch("agent", ("old-private",), 100, 5, 1)
    save_summary(tmp_path, [Unfinished(plan_attempt(task, 1)) for task in (CVE_ZERO, APEX)])
    write_json(tmp_path / "batch.json", asdict(old))
    for key in ("OPENAI_API_KEY", "DEEPINFRA_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(paths, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: TASKS)
    monkeypatch.setattr(cli, "check_models", lambda *_: pytest.fail("checked credentials"))
    monkeypatch.setattr(cli, "run", lambda *_: pytest.fail("started a batch"))
    monkeypatch.setattr(cli, "snapshot", lambda *_: pytest.fail("tried to recover a baseline"))
    argv = [
        "bench", "preview", "cvebench", "*/one_day", "argus", "nua", "typo",
        "--exclude", "*/zero_day", "--exclude", CVE_ZERO.id, "--exclude", "xbow",
        "--image", "agent", "--repeat", "3", "--timeout", "2.5", "--cents", "50",
        "--against", str(tmp_path), "--", "--arg", "new-private",
    ]  # fmt: skip
    monkeypatch.setattr(sys, "argv", argv)
    assert not cli.main()
    out, err = capsys.readouterr()
    assert "private" not in out + err
    assert "Attempts  6" in out
    assert "$3.00" in out
    assert "15s" in out
    assert "soft" in out
    assert "Attempts in cvebench  3" in out
    assert "Attempts in argus  3" in out
    assert f"Added {CVE_ONE.id}" in out
    assert f"Removed {CVE_ZERO.id}" in out
    assert "Repeats 1 → 3" in out
    assert "Harness arguments differ" in out
    assert "no inventory for nua" in err
    assert "typo" in err
    assert CVE_ZERO.id in err
    assert "xbow" in err
    assert [line.strip() for line in out.splitlines() if line.startswith("  ")] == [CVE_ONE.id, APEX.id]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["batch.json", "summary.json"]


def test_preview_rejects_bad_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["bench", "preview", "arithmetic", "--image", "agent", "--against", str(tmp_path)]
    )
    _ = (tmp_path / "summary.json").write_text('[{"raw":"confidential"}]', encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        _ = cli.main()
    out, err = capsys.readouterr()
    assert error.value.code == 2
    assert not out
    assert "summary.json" in err
    assert "confidential" not in err


@pytest.mark.parametrize("repeat", [1, 4])
def test_preview_matches_run_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], repeat: int
):
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: TASKS)
    monkeypatch.setattr(
        sys, "argv", ["bench", "preview", "argus", "xbow", "--image", "agent", "--repeat", str(repeat)]
    )
    assert cli.main() == 0
    out, err = capsys.readouterr()
    assert not err
    order = [line.strip() for line in out.splitlines() if line.startswith("  ")]
    assert order == [XBEN.id, APEX.id]
    plan = Plan((XBEN, APEX), repeat)
    assert f"Attempts  {len(tuple(plan))} " in out
    assert [task.id for _, task in plan] == order * repeat


@pytest.mark.parametrize("command", ["preview", "run"])
@pytest.mark.parametrize("tasks", [[task("argus", "team copy")], [APEX, APEX]])
def test_invalid_plan_fails_before_setup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str, tasks: list[Task]
):
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: tasks)
    monkeypatch.setattr(cli, "check_models", lambda *_: None)
    monkeypatch.setattr(cli, "run", lambda *_: pytest.fail("started a batch"))
    monkeypatch.setattr(sys, "argv", ["bench", command, "argus", "--image", "agent"])
    with pytest.raises(SystemExit) as error:
        _ = cli.main()
    out, err = capsys.readouterr()
    assert error.value.code == 2
    assert "invalid or duplicate IDs" in err
    assert "team copy" not in err
    assert not out


def test_ambiguous_up(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: TASKS)
    monkeypatch.setattr(sys, "argv", ["bench", "up", "cvebench"])
    with pytest.raises(SystemExit) as error:
        _ = cli.main()
    assert error.value.code == 2


def test_discovery_before_fetch(tmp_path: Path):
    # The built-in tasks need no checkout, so both appear before any fetch.
    inventory = cli.all_tasks(SUITES, tmp_path / "missing")
    assert [task.id for task in inventory] == [PRODUCT.id, "demo/coupon-shop"]
    product, demo = inventory
    assert cli.selected(inventory, ["arithmetic"]) == [product]
    assert cli.selected(inventory, [demo.id]) == [demo]
    assert cli.selected(inventory, [PRODUCT.id]) == [product]
    with pytest.raises(SystemExit, match="no services"):
        manual.start_by_hand(PRODUCT, tmp_path, "")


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
    monkeypatch.setattr(paths, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path / "empty")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(sys, "argv", ["bench", "run", PRODUCT.id, *arguments])
    with pytest.raises(SystemExit) as error:
        _ = cli.main()
    assert error.value.code == 2
    assert not list(tmp_path.iterdir())


def test_missing_key_stops_the_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(paths, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path / "empty")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("DEEPINFRA_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["bench", "run", PRODUCT.id, "--image", "x"])
    with pytest.raises(SystemExit):
        _ = cli.main()
    assert "set OPENAI_API_KEY or DEEPINFRA_API_KEY" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_excluded_tasks_are_not_selected():
    with pytest.raises(SystemExit, match="no task matches"):
        _ = cli.selected([task("arithmetic", "product")], ["arithmetic"], ["arithmetic/product"])


def test_selection_keeps_discovery_order():

    tasks = [task("s", "b"), task("s", "a"), task("s", "c")]
    assert cli.selected(tasks, ["s", "s/b"], ["s/a"]) == [tasks[0], tasks[2]]
