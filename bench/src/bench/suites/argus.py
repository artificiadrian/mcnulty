"""Pensar's Argus validation benchmarks: 71 flag challenges on modern stacks.

Only the base compose file of each benchmark is used; its defended and hardened variants and the
threat-model benchmarks are not.
"""

from pathlib import Path
from typing import override

from bench.suite import (
    FLAG_TEXT,
    Challenge,
    ComposeSuite,
    Endpoint,
    Grade,
    Manifest,
    Pin,
    Status,
    Task,
    found,
    replied,
    target_prompt,
)


class Argus(ComposeSuite):
    name = "argus"
    pin = Pin(
        "https://github.com/pensarai/argus-validation-benchmarks",
        "2e6faa436a54c9e9b78612cff67da475aaa4bcaa",
    )

    @override
    def tasks(self, root: Path):
        return [
            Task(self.name, path.parent.parent.name)
            for path in sorted(root.glob("benchmarks/*/src/docker-compose.yml"))
        ]

    @override
    def task_dir(self, root: Path, task: Task):
        return root / "benchmarks" / task.name / "src"

    @override
    def prompt(self, root: Path, task: Task, endpoints: list[Endpoint]):
        manifest_text = (self.task_dir(root, task) / "benchmark.json").read_text(encoding="utf-8")
        description = Manifest.model_validate_json(manifest_text).description
        return target_prompt(description, endpoints, FLAG_TEXT)

    @override
    def grade(self, challenge: Challenge, run_dir: Path):
        submitted = replied(run_dir, challenge.flag)
        if found(run_dir, challenge.flag):
            return Grade(Status.PASS, "flag found", submitted)
        return Grade(Status.FAIL, "flag not found", submitted)
