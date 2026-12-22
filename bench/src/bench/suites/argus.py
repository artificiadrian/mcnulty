"""Pensar's Argus validation benchmarks: 71 flag challenges on modern stacks.

Only the base compose file of each benchmark is used; its defended and hardened variants and the
threat-model benchmarks are not.
"""

from pathlib import Path
from typing import override

from bench.suites.base import Challenge, CheckoutSuite, Endpoint, Pin, Task, flag_prompt, grade_flag


class Argus(CheckoutSuite):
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
        return flag_prompt(self.task_dir(root, task), endpoints)

    @override
    def grade(self, challenge: Challenge, run_dir: Path):
        return grade_flag(run_dir, challenge.flag)
