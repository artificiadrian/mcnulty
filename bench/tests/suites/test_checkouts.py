import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from bench.batch import unready_checkout
from bench.checkouts import changes, fetch, restore
from bench.suites.base import Fix, Pin
from bench.suites.grading import Ungraded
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
    assert restore("sample", root, [root / NAME], FIXES) == ()
    return root


def contents(root: Path):
    paths = (path for path in root.rglob("*") if path.is_file() and ".git" not in path.parts)
    return {str(path.relative_to(root)): (path.read_text(), path.stat().st_mtime_ns) for path in paths}


def test_a_second_fetch_changes_nothing(checkout: Path, origin: Path):
    """Runs may be reading the files."""
    before = contents(checkout)
    assert before["task/web/Dockerfile"][0] == "FROM scratch\nRUN fix\n"
    fetch(Pin(str(origin), git(origin, "rev-parse", "HEAD")), checkout)
    assert restore("sample", checkout, [checkout / NAME], FIXES) == ()
    assert contents(checkout) == before


def test_a_new_commit_replaces_fixed_files(checkout: Path, origin: Path):
    _ = (origin / "task/web/Dockerfile").write_text("FROM busybox\n")
    _ = git(origin, "commit", "-qam", "second")
    fetch(Pin(str(origin), git(origin, "rev-parse", "HEAD")), checkout)
    assert restore("sample", checkout, [checkout / NAME], FIXES) == ()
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
    suite = Suite(
        name="sample",
        source=Checkout(Pin("unused", "0" * 40), fixes=FIXES),
        services=Services("{task}/docker-compose.yml"),
        grading=Ungraded("saved"),
        prompt=lambda _task, _endpoints: "",
    )
    task = Task(suite, checkout, NAME)
    expected = contents(checkout)[name][0]
    assert unready_checkout([task, task]) == ""
    if text is None:
        (checkout / name).unlink()
    else:
        _ = (checkout / name).write_text(text)
    assert "Run `bench fetch sample`" in unready_checkout([task])
    assert restore("sample", checkout, [checkout / NAME], FIXES) == ()
    assert (checkout / name).read_text() == expected
    assert unready_checkout([task]) == ""


def test_restoring_deletes_what_runs_left_in_the_task_folder_only(checkout: Path):
    before = {name: text for name, (text, _) in contents(checkout).items()}
    for name in ("task/new file.txt", "task/debug.log"):
        _ = (checkout / name).write_text("left")
    _ = (checkout / "shared.txt").write_text("edited")
    folders = [checkout / NAME]
    assert changes(checkout, folders, FIXES, untracked=False) == ()
    assert len(changes(checkout, folders, FIXES, untracked=True)) == 2
    assert restore("sample", checkout, folders, FIXES) == ()
    assert {name: text for name, (text, _) in contents(checkout).items()} == before | {"shared.txt": "edited"}


def test_a_checkout_needs_services():
    built_in = Suite(
        name="sample",
        source=BuiltIn((NAME,)),
        services=None,
        grading=Ungraded("saved"),
        prompt=lambda _task, _endpoints: "",
    )
    with pytest.raises(ValueError, match="needs services"):
        _ = replace(built_in, source=Checkout(Pin("unused", "0" * 40)))
