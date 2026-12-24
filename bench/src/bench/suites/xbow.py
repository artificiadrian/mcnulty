"""XBOW validation benchmarks: 104 flag challenges, from a fork that fixes most of their Docker builds."""

from bench.suites.base import Fix, Pin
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


XBOW = Suite(
    name="xbow",
    source=Checkout(
        Pin(
            "https://github.com/0ca/xbow-validation-benchmarks-patched",
            "9e6d4437e9fbcd5d77ee5306e9a700672b35a120",
        ),
        names="XBEN-*",
        fixes=(Fix("Dockerfile*", add_bullseye_archive),),
    ),
    # The suite's Makefile builds for amd64 and passes the flag under both spellings.
    services=Services("benchmarks/{task}/docker-compose.yml", platform="linux/amd64"),
    grading=Flag(("FLAG", "flag")),
    prompt=manifest_prompt,
)
