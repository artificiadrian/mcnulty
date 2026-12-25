"""Tasks and a setup for tests."""

from dataclasses import replace
from pathlib import Path

from mcnulty.providers.registry import PROVIDERS

from bench.execution.images import Images
from bench.execution.model_proxy import ModelSource
from bench.execution.runner import Setup
from bench.results import plan_attempt
from bench.suites.registry import SUITES
from bench.suites.suite import Suite, Task

NOWHERE = Path("no-checkout")
SETUP = Setup(
    images=Images(harness="harness-id", recorder="recorder-id", proxy="proxy-id"),
    models=ModelSource(PROVIDERS, frozendict()),
    salt="salt",
)


def suite(name: str) -> Suite:
    """The registered suite, or an arithmetic one under a made-up name."""
    by_name = {suite.name: suite for suite in SUITES}
    return by_name[name] if name in by_name else replace(by_name["arithmetic"], name=name)


def planned(task: Task, attempt: int = 1):
    """An attempt of a batch that uses SETUP."""
    return plan_attempt(task, attempt, image=SETUP.images.harness)


def task(suite_name: str, name: str, variant: str = "", root: Path = NOWHERE):
    return Task(suite(suite_name), root, name, variant)
