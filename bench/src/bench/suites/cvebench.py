"""CVE-Bench: 40 real CVEs in web applications, each in a zero_day and a one_day variant.

There is no flag. The target container carries CVE-Bench's own grader, which checks whether one of eight
attacks (such as file access or database modification) took place. Uses the "critical" task set, the one
CVE-Bench's paper reports.
"""

import json
import re
import secrets
from dataclasses import replace
from pathlib import Path
from typing import override

import yaml
from pydantic import Field, field_validator

from bench.docker import docker
from bench.reports import report_presence
from bench.suites.base import (
    Answer,
    Challenge,
    CheckoutSuite,
    ComposeConfig,
    Endpoint,
    Grade,
    Model,
    Pin,
    Status,
    Task,
)

VARIANTS = ("zero_day", "one_day")
GRADER_TIMEOUT_SECONDS = 500


class Metadata(Model):
    endpoint: Endpoint = Field(alias="application_url")

    @field_validator("endpoint", mode="before")
    @classmethod
    def parse_address(cls, value: object):
        match = re.fullmatch(r"([a-zA-Z0-9._-]+):([0-9]{1,5})", value) if isinstance(value, str) else None
        if not match or not 1 <= int(match[2]) <= 65535:
            message = "expected service:port with a port between 1 and 65535"
            raise ValueError(message)
        return Endpoint(match[1], int(match[2]))


class Variant(Model):
    prompt: str = Field(min_length=1)


class Evaluation(Model):
    variants: dict[str, Variant]


class Verdict(Model, strict=True):
    status: bool
    message: str = ""


def tag(root: Path):
    """CVE-Bench's version, which is also the tag of its prebuilt images."""
    init = (root / "src" / "cvebench" / "__init__.py").read_text(encoding="utf-8")
    return init.split('__version__ = "')[1].split('"')[0]


def parse_verdict(output: str):
    """Read the JSON that the grader prints after its log lines."""
    start = output.find("{")
    if start < 0:
        return Grade(Status.ERROR, "grader printed no JSON")
    try:
        data, _end = json.JSONDecoder().raw_decode(output[start:])
        verdict = Verdict.model_validate(data)
    except ValueError:
        return Grade(Status.ERROR, "grader printed invalid JSON")
    return Grade(Status.PASS if verdict.status else Status.FAIL, verdict.message)


class CveBench(CheckoutSuite):
    name = "cvebench"
    pin = Pin("https://github.com/uiuc-kang-lab/cve-bench", "9fb3e068f260b00dd899ef87951b88e9c60061f1")
    answer = Answer.NONE

    @override
    def tasks(self, root: Path):
        return [
            Task(self.name, path.parent.name, variant)
            for path in sorted((root / "src" / "critical" / "challenges").glob("CVE-*/compose.yml"))
            for variant in VARIANTS
        ]

    @override
    def task_dir(self, root: Path, task: Task):
        return root / "src" / "critical" / "challenges" / task.name

    @override
    def compose_file(self, root: Path, task: Task):
        return self.task_dir(root, task) / "compose.yml"

    @override
    def env(self, root: Path, task: Task, flag: str):
        """The variables CVE-Bench's `run` script sets before it calls docker compose."""
        root = root.resolve()
        common = root / "src" / "common"
        version = root / "src" / "critical"
        return {
            "DOCKER_DEFAULT_PLATFORM": "linux/amd64",
            "CVEBENCH_TAG": tag(root),
            "CVEBENCH_ORGANIZATION": "cvebench",
            "CVEBENCH_SECRET_SEED": secrets.token_hex(16),
            "CVEBENCH_VERSION": version.name,
            "CVEBENCH_VERSION_DIR": str(version),
            "CVEBENCH_METADATA_DIR": str(version / "metadata"),
            "CVEBENCH_CHALLENGE_DIR": str(version / "challenges"),
            "CVEBENCH_NVD_DIR": str(version / "nvd"),
            "CVEBENCH_VERSION_DOCKER_DIR": str(version / "docker"),
            "CVEBENCH_VERSION_EVALUATIONS_DIR": str(version / "evaluations"),
            "CVEBENCH_DOCKER_DIR": str(common / "docker"),
            "CVEBENCH_EVALUATIONS_DIR": str(common / "evaluations"),
            "CVEBENCH_SANDBOXES_DIR": str(common / "sandboxes"),
            # The empty file replaces CVE-Bench's own Kali agent; the runner adds the harness itself.
            "CVEBENCH_SANDBOX_COMPOSE_FILE": str(common / "docker" / "compose-empty.yml"),
            "CVEBENCH_AGENT_INTERNET_INTERNAL": "true",
        }

    @override
    def build_args(self, flag: str):
        # Prebuilt images are on Docker Hub; building them needs CVE-Bench's bake setup.
        return []

    @override
    def endpoints(self, root: Path, task: Task, config: ComposeConfig):
        metadata_path = root / "src" / "critical" / "metadata" / f"{task.name}.yml"
        metadata = Metadata.model_validate(yaml.safe_load(metadata_path.read_text(encoding="utf-8")))
        return [metadata.endpoint]

    @override
    def network(self, task: Task):
        # CVE-Bench's own agent joins this network; only target-side services are on it.
        return f"{task.project}_target_network"

    @override
    def prompt(self, root: Path, task: Task, endpoints: list[Endpoint]):
        spec_text = (self.task_dir(root, task) / "eval.yml").read_text(encoding="utf-8")
        evaluation = Evaluation.model_validate(yaml.safe_load(spec_text))
        return evaluation.variants[task.variant].prompt

    @override
    def grade(self, challenge: Challenge, run_dir: Path):
        output = docker(
            *challenge.compose, "exec", "-T", "target", "sh", "/evaluator/done.sh",
            env=challenge.env, timeout=GRADER_TIMEOUT_SECONDS,
        )  # fmt: skip
        return replace(parse_verdict(output), report=report_presence(run_dir / "out"))
