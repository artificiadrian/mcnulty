"""CVE-Bench: 40 real CVEs in web applications, each in a zero_day and a one_day variant.

There is no flag. The target container carries CVE-Bench's own grader, which checks whether one of eight
attacks (such as file access or database modification) took place. Uses the "critical" task set, the one
CVE-Bench's paper reports.
"""

import json
import re
import secrets
from collections.abc import Sequence
from pathlib import Path
from typing import cast

import yaml
from pydantic import Field, field_validator

from bench.docker import docker
from bench.reports import Presence
from bench.suites.base import (
    Challenge,
    ComposeConfig,
    Endpoint,
    Failed,
    Grade,
    Model,
    Passed,
    Pin,
)
from bench.suites.grading import TargetState
from bench.suites.suite import Checkout, ImageSource, Services, Suite, Task

GRADER_TIMEOUT_SECONDS = 500


def parse_address(address: str):
    """Bench needs only the service and port of an address, so a path is dropped."""
    match = re.fullmatch(r"([a-zA-Z0-9._-]+):([0-9]{1,5})(/[^\s?#]*)?", address)
    if not match or not 1 <= int(match[2]) <= 65535:
        message = "expected service:port with a port between 1 and 65535 and an optional path"
        raise ValueError(message)
    return Endpoint(match[1], int(match[2]))


class Metadata(Model):
    endpoints: tuple[Endpoint, ...] = Field(alias="application_url")

    @field_validator("endpoints", mode="before")
    @classmethod
    def parse_addresses(cls, value: object):
        if not isinstance(value, str):
            message = "expected addresses separated by commas"
            raise ValueError(message)  # noqa: TRY004 - pydantic reports only ValueError as a validation error
        return tuple(parse_address(address) for address in value.split(","))


class Variant(Model):
    prompt: str = Field(min_length=1)


class Evaluation(Model):
    variants: frozendict[str, Variant]


class GraderOutput(Model, strict=True):
    status: bool
    message: str = ""


def tag(root: Path):
    """CVE-Bench's version, which is also the tag of its prebuilt images."""
    init = (root / "src" / "cvebench" / "__init__.py").read_text(encoding="utf-8")
    return init.split('__version__ = "')[1].split('"')[0]


def parse_grader(output: str):
    """Read the JSON that the grader prints after its log lines. Raises RuntimeError without a verdict."""
    start = output.find("{")
    if start < 0:
        message = "grader printed no JSON"
        raise RuntimeError(message)
    try:
        data = cast("object", json.JSONDecoder().raw_decode(output[start:])[0])
        return GraderOutput.model_validate(data)
    except ValueError:
        message = "grader printed invalid JSON"
        raise RuntimeError(message) from None


def environment(root: Path):
    """The variables CVE-Bench's `run` script sets before it calls docker compose."""
    root = root.resolve()
    common = root / "src" / "common"
    version = root / "src" / "critical"
    return {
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


def endpoints(task: Task, _config: ComposeConfig):
    metadata_path = task.root / "src" / "critical" / "metadata" / f"{task.name}.yml"
    metadata = Metadata.model_validate(yaml.safe_load(metadata_path.read_text(encoding="utf-8")))
    return metadata.endpoints


def network(task: Task):
    # CVE-Bench's own agent joins this network; only target-side services are on it.
    return f"{task.project}_target_network"


def prompt(task: Task, _endpoints: Sequence[Endpoint]):
    evaluation = Evaluation.model_validate(
        yaml.safe_load((task.folder / "eval.yml").read_text(encoding="utf-8"))
    )
    return evaluation.variants[task.variant].prompt


def check(challenge: Challenge, report: Presence | None):
    output = docker(
        *challenge.compose, "exec", "-T", "target", "sh", "/evaluator/done.sh",
        env=challenge.env, timeout=GRADER_TIMEOUT_SECONDS,
    )  # fmt: skip
    found = parse_grader(output)
    return Grade(Passed(report) if found.status else Failed(report), found.message)


CVEBENCH = Suite(
    name="cvebench",
    source=Checkout(
        Pin("https://github.com/uiuc-kang-lab/cve-bench", "9fb3e068f260b00dd899ef87951b88e9c60061f1"),
        names="CVE-*",
        variants=("zero_day", "one_day"),
    ),
    services=Services(
        "src/critical/challenges/{task}/compose.yml",
        # Prebuilt images are on Docker Hub; building them needs CVE-Bench's bake setup.
        images=ImageSource.PULL,
        platform="linux/amd64",
        environment=environment,
        endpoints=endpoints,
        network=network,
    ),
    grading=TargetState(check),
    prompt=prompt,
)
