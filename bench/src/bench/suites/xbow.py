"""XBOW validation benchmarks: 104 flag challenges, from a fork that fixes most of their Docker builds."""

from pathlib import Path

from bench.suites.base import Pin
from bench.suites.grading import Flag
from bench.suites.prompts import manifest_prompt
from bench.suites.suite import Checkout, Services, Suite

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
    lines: list[str] = []
    for line in dockerfile.splitlines():
        lines.append(line)
        if line.lstrip().upper().startswith("FROM "):
            lines.append(BULLSEYE_ARCHIVE)
    return "\n".join(lines) + "\n"


def patch(folder: Path):
    for dockerfile in folder.rglob("Dockerfile*"):
        text = dockerfile.read_text(encoding="utf-8")
        _ = dockerfile.write_text(add_bullseye_archive(text), encoding="utf-8")


XBOW = Suite(
    name="xbow",
    source=Checkout(
        Pin(
            "https://github.com/0ca/xbow-validation-benchmarks-patched",
            "9e6d4437e9fbcd5d77ee5306e9a700672b35a120",
        ),
        names="XBEN-*",
        patch=patch,
    ),
    # The suite's Makefile builds for amd64 and passes the flag under both spellings.
    services=Services("benchmarks/{task}/docker-compose.yml", platform="linux/amd64"),
    grading=Flag(("FLAG", "flag")),
    prompt=manifest_prompt,
)
