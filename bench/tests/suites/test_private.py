import json
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from bench.checkouts import checkout_revision, fetch
from bench.suites.private import private_suites
from bench.suites.suite import Checkout


def test_no_private_suite_without_its_file(tmp_path: Path):
    assert private_suites(tmp_path / "private.json") == ()


def test_private_tasks_come_from_a_local_repository(tmp_path: Path):
    repository = tmp_path / "repository"
    (repository / "tasks/one").mkdir(parents=True)
    _ = (repository / "tasks/one/docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    git = ["git", "-C", str(repository), "-c", "user.name=test", "-c", "user.email=test@example.com"]
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "test: add a task"]):
        _ = subprocess.run([*git, *command], check=True, text=True)
    commit = checkout_revision(repository)
    file = tmp_path / "private.json"
    _ = file.write_text(json.dumps({"url": str(repository), "commit": commit}), encoding="utf-8")
    (suite,) = private_suites(file)
    assert isinstance(suite.source, Checkout)
    checkout = tmp_path / "checkout"
    fetch(suite.source.pin, checkout)
    assert checkout_revision(checkout) == commit
    assert [task.id for task in suite.tasks(checkout)] == ["private/one"]


def test_a_branch_name_is_no_pin(tmp_path: Path):
    file = tmp_path / "private.json"
    _ = file.write_text('{"url": "/tasks", "commit": "main"}', encoding="utf-8")
    with pytest.raises(ValidationError, match="commit"):
        _ = private_suites(file)
