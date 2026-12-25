import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from bench.checkouts import CheckoutError, checkout_lock, checkout_revision, fetch, ready_checkouts, restore
from bench.locks import BusyError, exclusive
from bench.suites.base import Fix, Pin
from bench.suites.grading import ExactText, Flag
from bench.suites.suite import BuiltIn, Checkout, Services, Suite, Task

NAME = "task"
# Not idempotent, like the fix to XBOW's Dockerfiles.
FIXES = (Fix("Dockerfile*", lambda text: text + "RUN fix\n"),)


def git(root: Path, *args: str):
    identity = ("-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false")
    command = ["git", "-C", str(root), *identity, *args]
    return subprocess.run(command, check=True, text=True, capture_output=True).stdout.strip()


@pytest.fixture
def origin(tmp_path: Path):
    """A suite's repository with one task and one file outside the task's folder."""
    root = tmp_path / "origin"
    (root / NAME / "web").mkdir(parents=True)
    files = {
        "task/docker-compose.yml": "services: {}\n",
        "task/app.py": "committed",
        "task/web/Dockerfile": "FROM scratch\n",
        "shared.txt": "shared",
        ".gitignore": "*.log\n",
    }
    for name, text in files.items():
        _ = (root / name).write_text(text)
    _ = git(root, "init", "-q")
    _ = git(root, "add", ".")
    _ = git(root, "commit", "-q", "-m", "first")
    return root


@pytest.fixture
def checkout(origin: Path, tmp_path: Path):
    root = tmp_path / "checkout"
    fetch(Pin(str(origin), git(origin, "rev-parse", "HEAD")), root)
    restore(root, [root / NAME], FIXES)
    return root


def test_a_fetch_finishes_what_an_interrupted_one_began(origin: Path, tmp_path: Path):
    root = tmp_path / "checkout"
    root.mkdir()
    _ = git(root, "init", "-q")
    fetch(Pin(str(origin), git(origin, "rev-parse", "HEAD")), root)
    assert (root / NAME / "app.py").read_text() == "committed"


def test_a_suite_may_move(checkout: Path, origin: Path, tmp_path: Path):
    _ = (origin / "shared.txt").write_text("moved")
    _ = git(origin, "commit", "-qam", "second")
    moved = origin.rename(tmp_path / "moved")
    fetch(Pin(str(moved), git(moved, "rev-parse", "HEAD")), checkout)
    assert (checkout / "shared.txt").read_text() == "moved"


def sample(root: Path):
    suite = Suite(
        name="sample",
        source=Checkout(Pin("unused", "0" * 40), fixes=FIXES),
        services=Services("{task}/docker-compose.yml"),
        grading=ExactText("42", "answer"),
        prompt=lambda _task, _endpoints: "",
    )
    return Task(suite, root, NAME)


def contents(root: Path):
    paths = (path for path in root.rglob("*") if path.is_file() and ".git" not in path.parts)
    return {str(path.relative_to(root)): path.read_text() for path in paths}


def test_git_never_uses_the_repository_around_a_checkout(checkout: Path):
    inside = checkout / "nested"
    inside.mkdir()
    assert checkout_revision(checkout) == git(checkout, "rev-parse", "HEAD")
    assert checkout_revision(inside) is None
    with pytest.raises(CheckoutError, match="not a git repository"):
        restore(inside, [inside], FIXES)


def test_a_failed_download_names_its_reason(tmp_path: Path):
    with pytest.raises(CheckoutError, match="does not appear to be a git repository"):
        fetch(Pin(str(tmp_path / "missing"), "a" * 40), tmp_path / "target")


def test_a_second_fetch_changes_nothing(checkout: Path, origin: Path):
    before = contents(checkout)
    assert before["task/web/Dockerfile"] == "FROM scratch\nRUN fix\n"
    fetch(Pin(str(origin), git(origin, "rev-parse", "HEAD")), checkout)
    restore(checkout, [checkout / NAME], FIXES)
    assert contents(checkout) == before


def test_a_new_commit_replaces_fixed_files(checkout: Path, origin: Path):
    _ = (origin / "task/web/Dockerfile").write_text("FROM busybox\n")
    _ = git(origin, "commit", "-qam", "second")
    fetch(Pin(str(origin), git(origin, "rev-parse", "HEAD")), checkout)
    restore(checkout, [checkout / NAME], FIXES)
    assert (checkout / "task/web/Dockerfile").read_text() == "FROM busybox\nRUN fix\n"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("task/app.py", "edited"),
        ("task/web/Dockerfile", "FROM scratch\n"),
        ("task/web/Dockerfile", "FROM scratch\nRUN fix\nRUN fix\n"),
        ("task/app.py", None),
    ],
)
def test_a_run_needs_the_fetched_files(checkout: Path, name: str, text: str | None):
    task = sample(checkout)
    expected = contents(checkout)[name]
    with ready_checkouts([task, task]):
        pass
    if text is None:
        (checkout / name).unlink()
    else:
        _ = (checkout / name).write_text(text)
    with (
        pytest.raises(CheckoutError, match=f"{name} changed. Run `bench fetch sample`"),
        ready_checkouts([task]),
    ):
        pytest.fail("the files changed")
    restore(checkout, [checkout / NAME], FIXES)
    assert (checkout / name).read_text() == expected
    with ready_checkouts([task]):
        pass


def test_windows_line_ends_of_a_fixed_file_are_no_edit(checkout: Path, origin: Path):
    """The fix rewrites them, which must not look like an edit."""
    _ = (origin / "task/web/Dockerfile").write_bytes(b"FROM busybox\r\nRUN a\r\n")
    _ = git(origin, "commit", "-qam", "second")
    fetch(Pin(str(origin), git(origin, "rev-parse", "HEAD")), checkout)
    restore(checkout, [checkout / NAME], FIXES)
    with ready_checkouts([sample(checkout)]):
        pass


def test_a_fetch_and_a_batch_exclude_each_other(checkout: Path):
    task, lock = sample(checkout), checkout_lock("sample", checkout)
    with (
        ready_checkouts([task]),
        ready_checkouts([task]),
        pytest.raises(BusyError),
        exclusive(lock, wait=False),
    ):
        pytest.fail("a batch reads the files")
    with (
        exclusive(lock, wait=False),
        pytest.raises(CheckoutError, match="is running"),
        ready_checkouts([task]),
    ):
        pytest.fail("a fetch writes the files")


def test_restoring_deletes_what_runs_left_in_the_task_folder_only(checkout: Path):
    before = contents(checkout)
    for name in ("task/new file.txt", "task/debug.log"):
        _ = (checkout / name).write_text("left")
    _ = (checkout / "shared.txt").write_text("edited")
    folders = [checkout / NAME]
    restore(checkout, folders, FIXES)
    assert contents(checkout) == before | {"shared.txt": "edited"}


def test_a_checkout_and_a_flag_need_services():
    built_in = Suite(
        name="sample",
        source=BuiltIn((NAME,)),
        services=None,
        grading=ExactText("42", "answer"),
        prompt=lambda _task, _endpoints: "",
    )
    with pytest.raises(ValueError, match="needs services"):
        _ = replace(built_in, source=Checkout(Pin("unused", "0" * 40)))
    with pytest.raises(ValueError, match="hides a flag"):
        _ = replace(built_in, grading=Flag())
