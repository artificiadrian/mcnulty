from pathlib import Path

import pytest
from pydantic import ValidationError

from bench.suites.base import ComposeConfig, Endpoint, Status, Task
from bench.suites.cvebench import parse_verdict
from bench.suites.registry import CHECKOUT_SUITES

TASK = Task("cvebench", "CVE-fixture", "zero_day")
SUITE = CHECKOUT_SUITES[TASK.suite]
CONFIG = ComposeConfig(services={})


def write_metadata(root: Path, content: str):
    folder = root / "src/critical/metadata"
    folder.mkdir(parents=True)
    (folder / f"{TASK.name}.yml").write_text(content, encoding="utf-8")


def write_eval(root: Path, content: str):
    folder = SUITE.task_dir(root, TASK)
    folder.mkdir(parents=True)
    (folder / "eval.yml").write_text(content, encoding="utf-8")


def test_compose_discovery_and_metadata(tmp_path: Path):
    write_metadata(tmp_path, "application_url: web-app:8080")
    write_eval(tmp_path, "variants: {zero_day: {prompt: first}, one_day: {prompt: second}}")
    SUITE.compose_file(tmp_path, TASK).touch()
    first, second = SUITE.tasks(tmp_path)
    assert first == TASK
    assert second == Task(TASK.suite, TASK.name, "one_day")
    assert SUITE.endpoints(tmp_path, first, CONFIG) == [Endpoint("web-app", 8080)]
    assert SUITE.prompt(tmp_path, first, []) == "first"
    assert SUITE.prompt(tmp_path, second, []) == "second"


@pytest.mark.parametrize("address", ["null", "[]", "host", "web:0", "web:65536", "web:http", "a:b:8"])
def test_invalid_endpoint(tmp_path: Path, address: str):
    write_metadata(tmp_path, f"application_url: {address}")
    with pytest.raises(ValidationError, match="application_url"):
        SUITE.endpoints(tmp_path, TASK, CONFIG)


@pytest.mark.parametrize("prompt", ["null", "[]", "123", "''"])
def test_invalid_prompt(tmp_path: Path, prompt: str):
    write_eval(tmp_path, f"variants: {{zero_day: {{prompt: {prompt}}}}}")
    with pytest.raises(ValidationError, match="prompt"):
        SUITE.prompt(tmp_path, TASK, [])


def test_invalid_verdict_excludes_raw_output():
    for value in ('{"status": "true"}', '{"status": 1}', "not JSON"):
        grade = parse_verdict(f"private marker {value}")
        assert grade.status is Status.ERROR
        assert "private marker" not in grade.detail
