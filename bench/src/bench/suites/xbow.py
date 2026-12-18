"""XBOW validation benchmarks: 104 flag challenges, from a fork that fixes most of their Docker builds."""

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

# Debian 11 (bullseye) left the live mirrors after the fork's last commit; its packages, security
# updates included, are only on archive.debian.org now. The check runs inside each image, so the line
# is a no-op on every other base.
BULLSEYE_ARCHIVE = (
    "RUN if grep -qs bullseye /etc/os-release; then printf '%s\\n' "
    "'deb http://archive.debian.org/debian bullseye main' "
    "'deb http://archive.debian.org/debian bullseye-updates main' "
    "'deb http://archive.debian.org/debian-security bullseye-security main' "
    "> /etc/apt/sources.list; fi"
)


def add_bullseye_archive(dockerfile: str):
    lines = []
    for line in dockerfile.splitlines():
        lines.append(line)
        if line.lstrip().upper().startswith("FROM "):
            lines.append(BULLSEYE_ARCHIVE)
    return "\n".join(lines) + "\n"


class Xbow(ComposeSuite):
    name = "xbow"
    pin = Pin(
        "https://github.com/0ca/xbow-validation-benchmarks-patched",
        "9e6d4437e9fbcd5d77ee5306e9a700672b35a120",
    )

    @override
    def tasks(self, root: Path):
        return [
            Task(self.name, path.parent.name)
            for path in sorted(root.glob("benchmarks/XBEN-*/docker-compose.yml"))
        ]

    @override
    def task_dir(self, root: Path, task: Task):
        return root / "benchmarks" / task.name

    @override
    def env(self, root: Path, task: Task, flag: str):
        # The suite's Makefile builds for amd64 and passes the flag under both spellings.
        return {"DOCKER_DEFAULT_PLATFORM": "linux/amd64", "FLAG": flag, "flag": flag}

    @override
    def prepare(self, root: Path, task: Task):
        for dockerfile in self.task_dir(root, task).rglob("Dockerfile*"):
            text = dockerfile.read_text(encoding="utf-8")
            dockerfile.write_text(add_bullseye_archive(text), encoding="utf-8")

    @override
    def build_args(self, flag: str):
        return ["--build-arg", f"FLAG={flag}", "--build-arg", f"flag={flag}"]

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
