import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from bench.execution import resources
from bench.suites.base import Pin, Task
from bench.suites.grading import Ungraded
from bench.suites.suite import BuiltIn, Checkout, Services, Suite

TASK = Task("sample", "task")
BUILT_IN = Suite(
    name="sample",
    source=BuiltIn((TASK,)),
    services=Services("{task}/docker-compose.yml"),
    grading=Ungraded("saved"),
    prompt=lambda _folder, _task, _endpoints: "",
)
FETCHED = replace(BUILT_IN, source=Checkout(Pin("https://example.com/suite", "0" * 40)))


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
    assert resources.down(BUILT_IN, repository, TASK) == []
    assert contents(repository) == before


def test_cleanup_resets_a_checkout(repository: Path):
    assert resources.down(FETCHED, repository, TASK) == []
    assert contents(repository) == {"app.py": "committed"}


def test_a_checkout_needs_services():
    with pytest.raises(ValueError, match="needs services"):
        replace(FETCHED, services=None)
