import subprocess
from pathlib import Path
from typing import override

import pytest

from bench.execution import resources
from bench.suites.base import Challenge, CheckoutSuite, ComposeSuite, Endpoint, Grade, Pin, Status, Task

TASK = Task("sample", "task")


class Services(ComposeSuite):
    name = "sample"

    @override
    def tasks(self, root: Path):
        return [TASK]

    @override
    def task_dir(self, root: Path, task: Task):
        return root / task.name

    @override
    def prompt(self, root: Path, task: Task, endpoints: list[Endpoint]):
        return ""

    @override
    def grade(self, challenge: Challenge, run_dir: Path):
        return Grade(Status.FAIL, "")


class Checkout(Services, CheckoutSuite):
    pin = Pin("https://example.com/suite", "0" * 40)


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A repository whose task folder has one edited, one untracked and one ignored file."""
    folder = tmp_path / TASK.name
    folder.mkdir()
    (folder / "app.py").write_text("committed")
    (tmp_path / ".gitignore").write_text("*.log\n")
    identity = ("-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false")
    for args in (("init", "-q"), ("add", "."), (*identity, "commit", "-q", "-m", "test")):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, text=True)
    (folder / "app.py").write_text("edited")
    (folder / "new.py").write_text("untracked")
    (folder / "debug.log").write_text("ignored")

    def nothing_left(_task: Task, **_kwargs: bool) -> dict[str, list[str]]:
        return {"container": [], "network": []}

    monkeypatch.setattr(resources, "inventory", nothing_left)
    return tmp_path


def contents(root: Path):
    return {path.name: path.read_text() for path in (root / TASK.name).iterdir()}


def test_cleanup_keeps_the_files_of_a_suite_that_is_not_a_checkout(repository: Path):
    before = contents(repository)
    assert resources.down(Services(), repository, TASK) == []
    assert contents(repository) == before


def test_cleanup_resets_a_checkout(repository: Path):
    assert resources.down(Checkout(), repository, TASK) == []
    assert contents(repository) == {"app.py": "committed"}
