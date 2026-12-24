import json
from dataclasses import asdict
from pathlib import Path

import pytest
from saved import changed, saved
from tasks import SETUP, task

from bench import batch as batches
from bench import cli
from bench.attempts import read_result, result_json
from bench.execution.resources import Images, Setup
from bench.locks import batch_lock, exclusive
from bench.results import (
    CANCELLED_EXIT,
    Batch,
    Revision,
    load_summary,
    plan_attempt,
    read_settings,
    save_summary,
)
from bench.revisions import CodeRevisions
from bench.suites.base import Status

pytestmark = pytest.mark.usefixtures("no_docker")
PRODUCT = task("arithmetic", "product")
OLD, NEW = "a" * 64, "b" * 64
CODE = CodeRevisions(runner=OLD, pricing=OLD)


def row(attempt: int, status: Status, image: str | None = "sha256:old", exit_code: int | None = None):
    """Unless the attempt was graded, its harness never ran to an end."""
    if status in {Status.PASS, Status.FAIL}:
        exit_code = 0
    planned = plan_attempt(PRODUCT, attempt)
    return saved(PRODUCT.id, status, attempt, image=image, answer=planned.answer, exit_code=exit_code)


@pytest.fixture
def stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A batch with a pass, an error, a fail, a cancelled attempt and one that never ran."""
    folder = tmp_path / "20261222-181426-639638"
    statuses = (Status.PASS, Status.ERROR, Status.FAIL, Status.CANCELLED, Status.INCOMPLETE)
    rows = [row(attempt, status) for attempt, status in enumerate(statuses, 1)]
    for done in rows[:4]:
        path = folder / done.planned.id
        path.mkdir(parents=True)
        _ = (path / "result.json").write_text(json.dumps(result_json(done)), encoding="utf-8")
    save_summary(folder, rows)
    settings = Batch("tag", (), 50, 1, 5, runtime="", runner_revision=OLD, pricing_revision=OLD)
    _ = (folder / "batch.json").write_text(json.dumps(asdict(settings)), encoding="utf-8")
    monkeypatch.setattr(batches, "build_images", lambda image: Images(harness=image, recorder="r", proxy="p"))
    return folder


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch):
    """The attempt numbers that ran, in order. Each one passes."""
    attempts: list[int] = []

    def run_task(_task: object, setup: Setup, *, attempt: int, run_dir: Path, **_kwargs: object):
        assert setup.images.harness == "sha256:old"
        run_dir.mkdir(parents=True)
        attempts.append(attempt)
        return row(attempt, Status.PASS)

    monkeypatch.setattr(batches, "run_task", run_task)
    return attempts


def statuses(folder: Path):
    return [row.status for row in load_summary(folder)]


def contents(folder: Path):
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_only_attempts_without_a_result_run_again(stopped: Path, ran: list[int]):
    kept = (stopped / PRODUCT.id / "1/result.json").read_bytes()
    assert batches.continue_batch(stopped, [PRODUCT], SETUP.models, "salt", CODE) == 1
    assert ran == [2, 4, 5]
    assert statuses(stopped) == [Status.PASS, Status.PASS, Status.FAIL, Status.PASS, Status.PASS]
    assert (stopped / PRODUCT.id / "1/result.json").read_bytes() == kept
    replaced = stopped / "replaced" / PRODUCT.id
    earlier = read_result((replaced / "2/1/result.json").read_bytes())
    assert earlier.status is Status.ERROR
    assert sorted(path.name for path in replaced.iterdir()) == ["2", "4"]
    settings = read_settings(stopped)
    assert settings
    assert settings.runner_revision == settings.pricing_revision == OLD


def test_a_finished_batch_has_nothing_to_continue(
    stopped: Path, ran: list[int], capsys: pytest.CaptureFixture[str]
):
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, "salt", CODE)
    ran.clear()
    before = contents(stopped)
    assert batches.continue_batch(stopped, [PRODUCT], SETUP.models, "salt", CODE) == 0
    assert not ran
    assert contents(stopped) == before
    assert "Nothing to continue" in capsys.readouterr().out


def test_a_continued_batch_can_stop_and_continue_again(
    stopped: Path, ran: list[int], monkeypatch: pytest.MonkeyPatch
):
    finish = batches.run_task

    def cancelled(*_args: object, attempt: int, run_dir: Path, **_kwargs: object):
        run_dir.mkdir(parents=True)
        return row(attempt, Status.CANCELLED)

    released: list[str] = []
    monkeypatch.setattr(batches, "release_harness", released.append)
    monkeypatch.setattr(batches, "run_task", cancelled)
    assert batches.continue_batch(stopped, [PRODUCT], SETUP.models, "salt", CODE) == CANCELLED_EXIT
    assert statuses(stopped)[1:] == [Status.CANCELLED, Status.FAIL, Status.INCOMPLETE, Status.INCOMPLETE]
    assert not released, "the batch still needs its harness image"
    monkeypatch.setattr(batches, "run_task", finish)
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, "salt", CODE)
    assert released == [stopped.name]
    assert ran == [2, 4, 5]
    assert sorted(path.name for path in (stopped / "replaced" / PRODUCT.id / "2").iterdir()) == ["1", "2"]


def test_a_result_saved_before_a_hard_kill_is_kept(stopped: Path, ran: list[int]):
    path = stopped / PRODUCT.id / "5"
    path.mkdir()
    _ = (path / "result.json").write_text(json.dumps(result_json(row(5, Status.PASS))), encoding="utf-8")
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, "salt", CODE)
    assert ran == [2, 4]


def test_changed_code_leaves_the_revision_unknown(
    stopped: Path, ran: list[int], capsys: pytest.CaptureFixture[str]
):
    changed = CodeRevisions(runner=NEW, pricing=OLD)
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, "salt", changed)
    assert ran
    settings = read_settings(stopped)
    assert settings
    assert (settings.runner_revision, settings.pricing_revision) == (None, OLD)
    assert "code changed" in capsys.readouterr().out


def test_the_agents_own_errors_stay(stopped: Path, ran: list[int]):
    crashed = row(1, Status.ERROR, exit_code=1)
    late = changed(row(2, Status.ERROR), timed_out=True)
    save_summary(stopped, [crashed, late, row(3, Status.ERROR)])
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, "salt", CODE)
    assert ran == [3]
    assert load_summary(stopped)[:2] == (crashed, late)


def test_a_named_attempt_runs_again_whatever_its_result(stopped: Path, ran: list[int]):
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, "salt", CODE, [f"{PRODUCT.id}/3"])
    assert ran == [2, 3, 4, 5]
    assert (stopped / "replaced" / PRODUCT.id / "3/1/result.json").is_file()


@pytest.mark.parametrize("problem", ["name", "task", "commit", "image", "settings", "summary"])
def test_a_refused_batch_stays_untouched(
    stopped: Path, ran: list[int], monkeypatch: pytest.MonkeyPatch, problem: str
):
    inventory = [] if problem == "task" else [PRODUCT]
    if problem == "commit":
        settings = Batch("tag", (), 50, 1, 5, revisions=(Revision(PRODUCT.suite.name, "c0"),))
        _ = (stopped / "batch.json").write_text(json.dumps(asdict(settings)), encoding="utf-8")
        monkeypatch.setattr(batches, "checkout_revision", lambda _: "c1")
    elif problem == "image":
        save_summary(stopped, [row(1, Status.ERROR), row(2, Status.ERROR, image=None)])
    elif problem == "settings":
        (stopped / "batch.json").unlink()
    elif problem == "summary":
        _ = (stopped / "summary.json").write_text("[{}]", encoding="utf-8")
    before = contents(stopped)
    with pytest.raises(batches.ContinueError):
        _ = batches.continue_batch(
            stopped, inventory, SETUP.models, "salt", CODE, [f"{PRODUCT.id}/9"] if problem == "name" else []
        )
    assert not ran
    assert contents(stopped) == before


def test_a_running_batch_is_refused(stopped: Path, ran: list[int], monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr("sys.argv", ["bench", "continue", str(stopped)])
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: [PRODUCT])
    with exclusive(batch_lock(stopped), wait=False), pytest.raises(SystemExit, match="is active"):
        _ = cli.main()
    assert not ran
