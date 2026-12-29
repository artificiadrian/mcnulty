"""Tasks, a setup and an installation for tests."""

import sys
from dataclasses import replace
from pathlib import Path

from mcnulty.providers.base import Pricing
from mcnulty.providers.registry import PROVIDERS

from bench.cli import Installation
from bench.execution.images import Images
from bench.execution.model_proxy import ModelSource
from bench.execution.runner import Setup
from bench.records import frozen
from bench.revisions import Code
from bench.saved.batches import Version, plan_attempt
from bench.suites.registry import SUITES
from bench.suites.suite import Suite, Task
from bench.terminal.output import read_console

NOWHERE = Path("no-checkout")
SETUP = Setup(
    images=Images(harness="harness-id", recorder="recorder-id", proxy="proxy-id", gateway="gateway-id"),
    models=ModelSource(PROVIDERS, frozen({"OPENAI_API_KEY": "PRIVATE_KEY"})),
)
PRICES = frozen({"openai/gpt-6-luna": Pricing(fresh=100, cached=10, written=125, output=500)})
CODE = Code(Version("c" * 40, patched=False, digest="a" * 64, prices=PRICES), patch="")


def suite(name: str) -> Suite:
    """The registered suite, or an arithmetic one under a made-up name."""
    by_name = {suite.name: suite for suite in SUITES}
    return by_name[name] if name in by_name else replace(by_name["arithmetic"], name=name)


def planned(task: Task, attempt: int = 1):
    """An attempt of a batch that uses SETUP."""
    return plan_attempt(task, attempt, image=SETUP.images.harness)


def task(suite_name: str, name: str, variant: str = "", root: Path = NOWHERE):
    return Task(suite(suite_name), root, name, variant)


def installation(root: Path, suites: tuple[Suite, ...] = SUITES, models: ModelSource = SETUP.models):
    """A Bench that keeps all its files below `root`, for `run_command`."""
    return Installation(
        suites=suites, models=models, checkouts=root / "checkouts", runs=root / "runs", code=CODE,
    )  # fmt: skip


def console():
    """Writes where the test's own output goes, as a pipe."""
    return read_console(sys.stdout, sys.stderr, {})


def add_checkouts(here: Installation, *names: str):
    """The Compose files by which Bench finds the tasks `names`, such as `xbow/a`."""
    for suite_name, name in (name.split("/") for name in names):
        file = suite(suite_name).services
        assert file
        path = file.path(task(suite_name, name, root=here.checkouts / suite_name))
        path.parent.mkdir(parents=True)
        path.touch()
