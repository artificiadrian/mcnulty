import json
from dataclasses import replace
from pathlib import Path

import pytest
from fake_docker import FakeDocker
from mcnulty.providers.base import Pricing
from saved import changed, saved
from tasks import CODE, SETUP, installation, task

from bench import batch as batches
from bench.cli import run_command
from bench.contract import CANCELLED_EXIT
from bench.execution.images import HARNESS_IMAGE
from bench.execution.runner import Setup
from bench.locks import batch_lock, exclusive
from bench.records import frozen
from bench.revisions import Code
from bench.saved.attempts import Planned, read_result, result_json
from bench.saved.batches import (
    Batch,
    Revision,
    Version,
    plan_attempt,
    read_settings,
    save_settings,
    save_summary,
    snapshot,
)
from bench.terminal.progress import Event, Remark, unseen
from bench.verdicts import Status

PRODUCT = task("arithmetic", "product")


def row(attempt: int, status: Status, image: str | None = "sha256:old", exit_code: int | None = None):
    """Unless the attempt was graded, its harness never ran to an end."""
    if status in {Status.PASS, Status.FAIL}:
        exit_code = 0
    planned = plan_attempt(PRODUCT, attempt)
    return saved(PRODUCT.id, status, attempt, image=image, answer=planned.answer, exit_code=exit_code)


@pytest.fixture
def stopped(tmp_path: Path):
    """A batch with a pass, an error, a fail, a cancelled attempt and one that never ran."""
    folder = tmp_path / "20261222-181426-639638"
    statuses = (Status.PASS, Status.ERROR, Status.FAIL, Status.CANCELLED, Status.INCOMPLETE)
    rows = [row(attempt, status) for attempt, status in enumerate(statuses, 1)]
    for done in rows[:4]:
        path = folder / done.planned.id
        path.mkdir(parents=True)
        _ = (path / "result.json").write_text(json.dumps(result_json(done)), encoding="utf-8")
    save_summary(folder, rows)
    save_settings(folder, Batch("tag", (), 50, 1, 5, runtime="", versions=(CODE.version,)))
    return folder


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch, docker: FakeDocker):
    """The attempt numbers that ran, in order. Each one passes."""
    attempts: list[int] = []
    docker.images["old"] = "sha256:old"

    def run_task(_task: object, planned: Planned, setup: Setup, *, run_dir: Path, **_kwargs: object):
        assert setup.images.harness == "sha256:old"
        run_dir.mkdir(parents=True)
        attempts.append(planned.attempt)
        return row(planned.attempt, Status.PASS)

    monkeypatch.setattr(batches, "run_task", run_task)
    return attempts


def statuses(folder: Path):
    return [row.status for row in snapshot(folder).rows]


def contents(folder: Path):
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_only_attempts_without_a_result_run_again(stopped: Path, ran: list[int]):
    kept = (stopped / PRODUCT.id / "1/result.json").read_bytes()
    assert batches.continue_batch(stopped, [PRODUCT], SETUP.models, CODE, unseen) == 1
    assert ran == [2, 4, 5]
    assert statuses(stopped) == [Status.PASS, Status.PASS, Status.FAIL, Status.PASS, Status.PASS]
    assert (stopped / PRODUCT.id / "1/result.json").read_bytes() == kept
    replaced = stopped / "replaced" / PRODUCT.id
    earlier = read_result((replaced / "2/1/result.json").read_bytes())
    assert earlier.status is Status.ERROR
    assert sorted(path.name for path in replaced.iterdir()) == ["2", "4"]
    settings = read_settings(stopped)
    assert settings
    assert settings.versions == (CODE.version,)


def test_a_finished_batch_has_nothing_to_continue(stopped: Path, ran: list[int]):
    shown: list[Event] = []
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, CODE, unseen)
    ran.clear()
    before = contents(stopped)
    assert batches.continue_batch(stopped, [PRODUCT], SETUP.models, CODE, shown.append) == 0
    assert not ran
    assert contents(stopped) == before
    assert shown == [Remark("Nothing to continue. Every attempt has an outcome.")]


def test_a_continued_batch_can_stop_and_continue_again(
    stopped: Path, ran: list[int], monkeypatch: pytest.MonkeyPatch, docker: FakeDocker
):
    finish, tag = batches.run_task, f"{HARNESS_IMAGE}:{stopped.name}"

    def cancelled(_task: object, planned: Planned, *_args: object, run_dir: Path, **_kwargs: object):
        run_dir.mkdir(parents=True)
        return row(planned.attempt, Status.CANCELLED)

    monkeypatch.setattr(batches, "run_task", cancelled)
    assert batches.continue_batch(stopped, [PRODUCT], SETUP.models, CODE, unseen) == CANCELLED_EXIT
    assert statuses(stopped)[1:] == [Status.CANCELLED, Status.FAIL, Status.INCOMPLETE, Status.INCOMPLETE]
    assert tag in docker.images, "the batch still needs its harness image"
    monkeypatch.setattr(batches, "run_task", finish)
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, CODE, unseen)
    assert tag not in docker.images
    assert ran == [2, 4, 5]
    assert sorted(path.name for path in (stopped / "replaced" / PRODUCT.id / "2").iterdir()) == ["1", "2"]


def test_a_result_saved_before_a_hard_kill_is_kept(stopped: Path, ran: list[int]):
    path = stopped / PRODUCT.id / "5"
    path.mkdir()
    _ = (path / "result.json").write_text(json.dumps(result_json(row(5, Status.PASS))), encoding="utf-8")
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, CODE, unseen)
    assert ran == [2, 4]


def test_changed_code_is_recorded_beside_the_old(stopped: Path, ran: list[int]):
    shown: list[Event] = []
    prices = {"openai/gpt-6-luna": Pricing(fresh=200, cached=10, written=125, output=500)}
    version = Version("d" * 40, patched=True, digest="b" * 64, prices=frozen(prices))
    changed = Code(version, patch="diff --git a b\n")
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, changed, shown.append)
    assert ran
    settings = read_settings(stopped)
    assert settings
    assert settings.versions == (CODE.version, version)
    assert (stopped / version.patch_name).read_text(encoding="utf-8") == changed.patch
    remarks = [event.text for event in shown if isinstance(event, Remark)]
    assert "code changed" in remarks[0]
    assert "Price of openai/gpt-6-luna input $0.10 → $0.20 per 1M tokens" in remarks


def test_the_agents_own_errors_stay(stopped: Path, ran: list[int]):
    crashed = row(1, Status.ERROR, exit_code=1)
    late = changed(row(2, Status.ERROR), timed_out=True)
    save_summary(stopped, [crashed, late, row(3, Status.ERROR)])
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, CODE, unseen)
    assert ran == [3]
    assert snapshot(stopped).rows[:2] == (crashed, late)


def test_a_named_attempt_runs_again_whatever_its_result(stopped: Path, ran: list[int]):
    _ = batches.continue_batch(stopped, [PRODUCT], SETUP.models, CODE, unseen, [f"{PRODUCT.id}/3"])
    assert ran == [2, 3, 4, 5]
    assert (stopped / "replaced" / PRODUCT.id / "3/1/result.json").is_file()


@pytest.mark.parametrize("problem", ["name", "task", "commit", "image", "settings", "summary"])
def test_a_refused_batch_stays_untouched(stopped: Path, ran: list[int], problem: str):
    inventory = [] if problem == "task" else [PRODUCT]
    if problem == "commit":
        # There is no checkout here at all.
        settings = Batch("tag", (), 50, 1, 5, revisions=(Revision(PRODUCT.suite.name, "c0"),))
        save_settings(stopped, settings)
    elif problem == "image":
        save_summary(stopped, [row(1, Status.ERROR), row(2, Status.ERROR, image=None)])
    elif problem == "settings":
        (stopped / "batch.json").unlink()
    elif problem == "summary":
        _ = (stopped / "summary.json").write_text("[{}]", encoding="utf-8")
    before = contents(stopped)
    with pytest.raises(batches.ContinueError):
        _ = batches.continue_batch(
            stopped, inventory, SETUP.models, CODE, unseen, [f"{PRODUCT.id}/9"] if problem == "name" else []
        )
    assert not ran
    assert contents(stopped) == before


def test_a_running_batch_is_refused(stopped: Path, ran: list[int]):
    with exclusive(batch_lock(stopped), wait=False), pytest.raises(SystemExit, match="is active"):
        _ = run_command(["continue", str(stopped)], installation(stopped.parent))
    assert not ran


def test_the_record_of_the_code_changes_only_with_the_code(stopped: Path, ran: list[int]):
    """The patch of an unchanged version stays, and an older batch keeps the fields it was saved with."""
    path = stopped / "batch.json"
    older = json.dumps({**json.loads(path.read_bytes()), "versions": [], "runner_revision": "abc"})
    kept = stopped / CODE.version.patch_name
    _ = kept.write_text("the first patch", encoding="utf-8")
    recorded = path.read_text(encoding="utf-8")
    other = Code(replace(CODE.version, patched=True), "a change to the dashboard")
    assert batches.continue_batch(stopped, [PRODUCT], SETUP.models, other, unseen) == 1
    assert ran == [2, 4, 5]
    assert kept.read_text(encoding="utf-8") == "the first patch"
    assert path.read_text(encoding="utf-8") == recorded

    _ = path.write_text(older, encoding="utf-8")
    again = [f"{PRODUCT.id}/1"]
    assert batches.continue_batch(stopped, [PRODUCT], SETUP.models, other, unseen, again) == 1
    assert path.read_text(encoding="utf-8") == older
