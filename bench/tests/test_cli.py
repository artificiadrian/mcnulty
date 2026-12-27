import os
import sys
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from mcnulty.providers.registry import PROVIDERS
from tasks import SETUP, add_checkouts, installation, suite, task

from bench import cli, paths
from bench.cli import Installation, read_installation, run_command, select
from bench.contract import CANCELLED_EXIT
from bench.saved.attempts import Unfinished
from bench.saved.batches import Batch, plan_attempt, save_summary, write_json
from bench.suites.registry import SUITES
from bench.suites.suite import Suite, Task

XBEN = task("xbow", "XBEN-001-24")
CVE_ZERO = task("cvebench", "CVE-2024-2624", "zero_day")
CVE_ONE = task("cvebench", "CVE-2024-2624", "one_day")
APEX = task("argus", "APEX-001-25")
PRODUCT = task("arithmetic", "product")
TASKS = [XBEN, CVE_ZERO, CVE_ONE, APEX]


@pytest.fixture
def here(tmp_path: Path):
    """An installation in which Bench finds TASKS, in that order."""
    found = installation(tmp_path, tuple(suite(name) for name in ("xbow", "cvebench", "argus", "drost")))
    add_checkouts(found, "xbow/XBEN-001-24", "cvebench/CVE-2024-2624", "argus/APEX-001-25")
    return found


def contents(root: Path):
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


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
    assert cli.selected(tasks, ["*"], ["cvebench/"]) == [XBEN]
    with pytest.raises(SystemExit, match="no task matches"):
        _ = cli.selected(tasks, ["xbow"], [XBEN.id])


def test_main_reads_this_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(paths, "PRIVATE", tmp_path / "private.json")
    monkeypatch.setattr(sys, "argv", ["bench", "list", "arithmetic"])
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    assert cli.main() == 0
    assert capsys.readouterr().out == f"{PRODUCT.id}\n"
    assert "OPENAI_API_KEY" not in os.environ
    here = cli.read_installation({"OPENAI_API_KEY": "fixture"})
    assert here.models.settings == {"OPENAI_API_KEY": "fixture"}
    assert here.suites == SUITES
    assert (here.checkouts, here.runs) == (paths.CHECKOUTS, paths.RUNS)
    names = [f"{provider.name}/{model.name}" for provider in PROVIDERS for model in provider.models]
    assert list(here.code.version.prices) == names
    _ = paths.PRIVATE.write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit, match="is unusable"):
        _ = cli.main()


def test_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    # The built-in tasks need no checkout, so both appear before any fetch.
    here = installation(tmp_path)
    assert run_command(["list"], here) == 0
    assert capsys.readouterr().out.split() == [PRODUCT.id, "demo/coupon-shop"]
    assert run_command(["list", "nothing"], here) == 0
    assert capsys.readouterr().out == ""


def test_option_defaults(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert run_command(["preview", "arithmetic", "--image", "agent"], installation(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "Attempts  1 " in out
    assert "spending limit $0.50" in out
    assert "timeouts 3600s" in out


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ([], "--image"),
        (["--image", "x", "--timeout", "nan"], "argument --timeout"),
        (["--image", "x", "--timeout", "0"], "argument --timeout"),
        (["--image", "x", "--cents", "0"], "argument --cents"),
        (["--image", "x", "--cents", "1.5"], "argument --cents"),
        (["--image", "x", "--repeat", "-1"], "argument --repeat"),
        (["--image", "x", "--env-file", "keys"], "--env-file"),
    ],
)
def test_invalid_options(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], problem: str
):
    with pytest.raises(SystemExit) as error:
        _ = run_command(["run", PRODUCT.id, *arguments], installation(tmp_path))
    assert error.value.code == 2
    assert problem in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_missing_key_stops_the_batch(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    here = installation(tmp_path, models=replace(SETUP.models, settings=frozendict()))
    with pytest.raises(SystemExit):
        _ = run_command(["run", PRODUCT.id, "--image", "x"], here)
    assert "set OPENAI_API_KEY or DEEPINFRA_API_KEY" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_preview_is_read_only(tmp_path: Path, here: cli.Installation, capsys: pytest.CaptureFixture[str]):
    baseline = tmp_path / "baseline"
    baseline.mkdir()
    save_summary(baseline, [Unfinished(plan_attempt(task, 1)) for task in (CVE_ZERO, APEX)])
    write_json(baseline / "batch.json", asdict(Batch("agent", ("old-private",), 100, 5, 1)))
    before = contents(tmp_path)
    argv = [
        "preview", "cvebench", "*/one_day", "argus", "drost", "typo",
        "--exclude", "*/zero_day", "--exclude", CVE_ZERO.id, "--exclude", "xbow",
        "--image", "agent", "--repeat", "3", "--timeout", "2.5", "--cents", "50",
        "--against", str(baseline), "--", "--arg", "new-private",
    ]  # fmt: skip
    # It needs no provider key either.
    assert run_command(argv, replace(here, models=replace(here.models, settings=frozendict()))) == 0
    out, err = capsys.readouterr()
    assert "private" not in out + err
    assert "Attempts  6" in out
    assert "$3.00" in out
    assert "15s" in out
    assert "one call per attempt can pass it" in out
    assert "Attempts in cvebench  3" in out
    assert "Attempts in argus  3" in out
    assert f"Added {CVE_ONE.id}" in out
    assert f"Removed {CVE_ZERO.id}" in out
    assert "Repeats 1 → 3" in out
    assert "Harness arguments differ" in out
    assert "no inventory for drost" in err
    assert "typo" in err
    assert CVE_ZERO.id in err
    assert "xbow" in err
    assert [line.strip() for line in out.splitlines() if line.startswith("  ")] == [CVE_ONE.id, APEX.id]
    assert contents(tmp_path) == before


def test_preview_rejects_bad_baseline(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    _ = (tmp_path / "summary.json").write_text('[{"raw":"confidential"}]', encoding="utf-8")
    argv = ["preview", "arithmetic", "--image", "agent", "--against", str(tmp_path)]
    with pytest.raises(SystemExit) as error:
        _ = run_command(argv, installation(tmp_path))
    out, err = capsys.readouterr()
    assert error.value.code == 2
    assert not out
    assert "summary.json" in err
    assert "confidential" not in err


@pytest.mark.parametrize("repeat", [1, 4])
def test_preview_matches_run_order(here: cli.Installation, capsys: pytest.CaptureFixture[str], repeat: int):
    argv = ["preview", "argus", "xbow", "--image", "agent", "--repeat", str(repeat)]
    assert run_command(argv, here) == 0
    out, err = capsys.readouterr()
    assert not err
    order = [line.strip() for line in out.splitlines() if line.startswith("  ")]
    assert order == [XBEN.id, APEX.id]
    assert f"Attempts  {2 * repeat} " in out


def test_run_refuses_patterns_that_match_nothing(
    tmp_path: Path, here: cli.Installation, capsys: pytest.CaptureFixture[str]
):
    before = contents(tmp_path)
    argv = ["run", "xbow", "xbow/typo", "drost", "--exclude", "argus/typo", "--exclude", "drost"]
    with pytest.raises(SystemExit) as error:
        _ = run_command([*argv, "--image", "agent"], here)
    err = capsys.readouterr().err
    assert error.value.code == 2
    assert "no task matches 'xbow/typo', 'drost', --exclude 'argus/typo'; see" in err
    assert "Run 'bench fetch drost'" in err
    assert contents(tmp_path) == before


def test_run_accepts_exclusions_that_change_nothing(here: cli.Installation):
    # One already excluded, one not selected, and a suite without a checkout.
    exclude = ["cvebench", CVE_ONE.id, "argus", "drost"]
    cli.check_patterns(TASKS, here.suites, ["xbow", "cvebench"], exclude)


@pytest.mark.parametrize(
    ("summary", "problem"),
    [
        ('[{"raw": "confidential"}]', "0.task: Field required"),
        ("confidential", "Invalid JSON"),
        (None, "No such file"),
    ],
)
def test_compare_says_why_a_batch_is_unusable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], summary: str | None, problem: str
):
    if summary is not None:
        _ = (tmp_path / "summary.json").write_text(summary, encoding="utf-8")
    with pytest.raises(SystemExit):
        _ = run_command(["compare", str(tmp_path), str(tmp_path)], installation(tmp_path))
    err = capsys.readouterr().err
    assert problem in err
    assert "confidential" not in err


@pytest.mark.parametrize("command", ["preview", "run"])
@pytest.mark.parametrize(
    ("suites", "name", "problem"),
    [
        ((suite("argus"),), "team copy", "invalid IDs: 'argus/team copy'"),
        ((suite("argus"), suite("argus")), "APEX-001-25", "duplicate IDs: 'argus/APEX-001-25'"),
    ],
)
def test_invalid_plan_fails_before_setup(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
    suites: tuple[Suite, ...],
    name: str,
    problem: str,
):
    here = installation(tmp_path, suites)
    add_checkouts(here, f"argus/{name}")
    before = contents(tmp_path)
    with pytest.raises(SystemExit) as error:
        _ = run_command([command, "argus", "--image", "agent"], here)
    out, err = capsys.readouterr()
    assert error.value.code == 2
    assert problem in err
    assert not out
    assert contents(tmp_path) == before


def test_up_starts_one_task_with_services(
    tmp_path: Path, here: cli.Installation, capsys: pytest.CaptureFixture[str]
):
    with pytest.raises(SystemExit) as error:
        _ = run_command(["up", "cvebench"], here)
    assert error.value.code == 2
    assert f"not 2: {CVE_ZERO.id}, {CVE_ONE.id}" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="no services"):
        _ = run_command(["up", PRODUCT.id], installation(tmp_path))


def test_unreadable_source_is_reported_without_a_traceback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "broken.py").symlink_to("missing")
    monkeypatch.setattr(paths, "REPOSITORY", tmp_path)
    monkeypatch.setattr(paths, "PACKAGE", tmp_path)
    with pytest.raises(SystemExit, match=r"broken\.py"):
        _ = read_installation({})


@pytest.mark.parametrize("argv", [["watch", "--no-browser"], ["list"], ["down", "xbow"]])
def test_ctrl_c_ends_a_command_without_a_traceback(
    here: Installation, monkeypatch: pytest.MonkeyPatch, argv: list[str]
):
    def interrupted(*_args: object, **_kwargs: object):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "execute", interrupted)
    assert run_command(argv, here) == CANCELLED_EXIT


def test_a_mistake_in_bench_keeps_its_traceback(here: Installation, monkeypatch: pytest.MonkeyPatch):
    def wrong(*_args: object):
        raise RuntimeError

    monkeypatch.setattr(cli, "execute", wrong)
    with pytest.raises(RuntimeError):
        _ = run_command(["list"], here)
