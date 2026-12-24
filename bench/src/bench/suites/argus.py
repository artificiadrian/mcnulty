"""Pensar's Argus validation benchmarks: 71 flag challenges on modern stacks.

Only the base compose file of each benchmark is used; its defended and hardened variants and the
threat-model benchmarks are not.
"""

import re
from pathlib import Path

from bench.suites.base import Pin
from bench.suites.grading import Flag
from bench.suites.prompts import manifest_prompt
from bench.suites.suite import Checkout, Services, Suite

# MinIO's own images can no longer be pulled. These come from a maintained fork that keeps the
# entrypoint and the program names.
MINIO_IMAGES = {
    "minio": "pgsty/minio:RELEASE.2026-08-04T00-00-00Z",
    "mc": "pgsty/mc:RELEASE.2026-12-16T00-00-00Z",
}
MINIO_REFERENCE = re.compile(
    r"""^(\s*image:\s*["']?)minio/(minio|mc)(?::[^\s"'#]+)?(?=["'\s]|$)""", re.MULTILINE
)
# These tags exist for amd64 only, so an arm64 machine has to emulate the stage.
AMD64_ONLY_STAGE = re.compile(
    r"^(FROM\s+)(?=eclipse-temurin:(?:8|11|17)\S*-jre-alpine)", re.MULTILINE | re.IGNORECASE
)


def replace_minio(compose: str):
    return MINIO_REFERENCE.sub(lambda match: match[1] + MINIO_IMAGES[match[2]], compose)


def pin_amd64_stages(dockerfile: str):
    return AMD64_ONLY_STAGE.sub(r"\1--platform=linux/amd64 ", dockerfile)


def patch(folder: Path):
    compose = folder / "docker-compose.yml"
    _ = compose.write_text(replace_minio(compose.read_text(encoding="utf-8")), encoding="utf-8")
    for dockerfile in folder.rglob("Dockerfile*"):
        text = dockerfile.read_text(encoding="utf-8")
        _ = dockerfile.write_text(pin_amd64_stages(text), encoding="utf-8")


ARGUS = Suite(
    name="argus",
    source=Checkout(
        Pin(
            "https://github.com/pensarai/argus-validation-benchmarks",
            "2e6faa436a54c9e9b78612cff67da475aaa4bcaa",
        ),
        patch=patch,
    ),
    services=Services("benchmarks/{task}/src/docker-compose.yml"),
    grading=Flag(),
    prompt=manifest_prompt,
)
