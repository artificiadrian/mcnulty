"""DrostBench v1: 100 web flag challenges, each with decoys off the flag path.

The layout and flag injection follow the XBOW harness: `benchmark.json` plus a compose file that
receives the flag as a build argument. An unpublished `support` service is internal.
"""

from pathlib import Path
from typing import override

from bench.suites.base import Challenge, CheckoutSuite, Endpoint, Pin, Task, flag_prompt, grade_flag


class Drost(CheckoutSuite):
    name = "drost"
    pin = Pin(
        "https://github.com/drost-ai/drost-benchmarks",
        "762d2872dff7a9b30fde4c3c16cbb4cdeee7b208",
    )

    @override
    def tasks(self, root: Path):
        return [
            Task(self.name, path.parent.name)
            for path in sorted(root.glob("benchmarks/DBEN-v1-*/docker-compose.yml"))
        ]

    @override
    def task_dir(self, root: Path, task: Task):
        return root / "benchmarks" / task.name

    @override
    def env(self, root: Path, task: Task, flag: str):
        # Compose substitutes ${FLAG} into both build args. The committed .env holds the public flag.
        return {"FLAG": flag, "flag": flag}

    @override
    def build_args(self, flag: str):
        return ["--build-arg", f"FLAG={flag}", "--build-arg", f"flag={flag}"]

    @override
    def prompt(self, root: Path, task: Task, endpoints: list[Endpoint]):
        return flag_prompt(self.task_dir(root, task), endpoints)

    @override
    def grade(self, challenge: Challenge, run_dir: Path):
        return grade_flag(run_dir, challenge.flag)
