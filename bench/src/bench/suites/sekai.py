"""SekaiCTF 2026 web challenges.

The event's four web challenges came with a source handout and reached their flag over HTTP. Bench
ships all four: `migurimental`, `filtered-reality`, `EnD` and `lt_w`.

Each attempt gets a fresh flag. The repository ships each challenge's flag as a file or in its
deployment config, so the suite keeps the committed value out of any image a run can reach and feeds
the per-attempt flag in instead:

- `migurimental` copies the committed flag into the image. The fix writes the per-attempt `FLAG` build
  argument into that file instead, so the image never holds the committed value.
- `filtered-reality` ships a placeholder flag and its boot script overwrites it from the `FLAG`
  environment variable, passed by its changes file.
- `EnD` holds the flag as the API's secret. The changes file passes it in, together with the key the
  front end and the API share and a session token for the admin.
- `lt_w` holds the flag as a cookie the admin bot carries. The changes file passes it to the bot.

Compose files of Bench's own (`sekai_changes/<task>.yml`) carry the per-task container changes; the
`fixes` are text repairs to source files that would otherwise not build. `migurimental` builds from
multi-architecture base images and runs natively. `filtered-reality` carries a headless-Chromium
service whose Linux build is amd64 only, so the fix pins its base image to `linux/amd64`; on an arm64
host it then runs under emulation, as `APEX-022-25` does in Argus. Emulation runs `filtered-reality`
several times slower, so on a non-amd64 host the suite widens `KEEPER_CYCLE` from its default to keep
its timing in proportion with native hardware; see `SUITES.md`. `EnD`'s admin bot carries the same kind
of amd64-only Chromium, so its changes file pins that one service to `linux/amd64`; the rest of `EnD`
runs on the host's own architecture. `lt_w` runs an admin bot that the handout does not ship; its changes
file rebuilds it from the deployment config with Chrome from Puppeteer, whose Chrome-for-Testing build ships
for both arm64 and amd64, so that service builds and runs natively on either host with no platform pin. The
flag is read with `Flag`, as in XBOW and DrostBench.
"""

import hmac
import platform
import secrets
from collections.abc import Mapping, Sequence
from pathlib import Path

from bench.suites.base import Endpoint, Fix, Pin
from bench.suites.files import Files
from bench.suites.grading import Flag
from bench.suites.prompts import FLAG_TEXT, target_prompt
from bench.suites.suite import Checkout, Services, Suite, Task

PIN = Pin("https://github.com/project-sekai-ctf/sekaictf-2026", "e35651f972e1c4f355c18427b3063a9ac98fb2cd")
CHANGES = Path(__file__).parent / "sekai_changes"

# Default cycle length of the filtered-reality keeper, in seconds, and the wider value used only where
# the amd64 image runs under emulation, which runs the container several times slower; the cycle is
# widened so its timing stays in proportion with native hardware.
KEEPER_CYCLE_DEFAULT = 60
KEEPER_CYCLE_EMULATED = 600

MIGURIMENTAL_FLAG_COPY = "COPY flag.txt /flag.txt"
MIGURIMENTAL_FLAG_BUILD = 'ARG FLAG\nRUN printf %s "$FLAG" > /flag.txt'


def bake_migurimental_flag(dockerfile: str):
    """Write the per-attempt flag into the file the apps read, instead of copying the committed one."""
    return dockerfile.replace(MIGURIMENTAL_FLAG_COPY, MIGURIMENTAL_FLAG_BUILD)


FILTERED_BASE = "FROM ubuntu:24.04\n"
FILTERED_BASE_AMD64 = "FROM --platform=linux/amd64 ubuntu:24.04\n"


def pin_filtered_amd64(dockerfile: str):
    """The headless-Chromium service is built only for amd64, so build the whole image for that platform."""
    return dockerfile.replace(FILTERED_BASE, FILTERED_BASE_AMD64)


KEEPER_CYCLE_CONST = "const CYCLE = 60;"
KEEPER_CYCLE_FROM_ENV = f"define('CYCLE', (int)(getenv('KEEPER_CYCLE') ?: {KEEPER_CYCLE_DEFAULT}));"


def cycle_from_env(keeper: str):
    """Read the keeper's cycle length from the environment, keeping its committed default when unset."""
    return keeper.replace(KEEPER_CYCLE_CONST, KEEPER_CYCLE_FROM_ENV)


def keeper_cycle() -> Mapping[str, str]:
    """Widen the keeper cycle only where the amd64 image runs under emulation, which a non-amd64 host does.
    On an amd64 host the variable stays unset and the keeper keeps its committed default."""
    if platform.machine().lower() in ("x86_64", "amd64"):
        return {}
    return {"KEEPER_CYCLE": str(KEEPER_CYCLE_EMULATED)}


def end_secret(flag: str) -> str:
    """The key the EnD front end and API share, which the API derives from its secret. The deployment
    hardcodes the derived value; Bench derives it from the per-attempt flag so the two agree. Both the
    derivation and its input are in the handout the harness receives."""
    return hmac.new(flag.encode(), b"api-auth", "sha256").hexdigest()[:16]


def environment(_root: Path, flag: str) -> Mapping[str, str]:
    """Extra compose variables. Each task's compose file reads only the ones it names, so values meant for
    one task are inert for the others."""
    secrets_for_end = (
        {"OAUTH_SECRET": flag, "API_KEY": end_secret(flag), "ADMIN_TOKEN": secrets.token_hex(32)}
        if flag
        else {}
    )
    return {**keeper_cycle(), **secrets_for_end}


def network(task: Task) -> str:
    """EnD puts the harness on the challenge's own Compose network; the other tasks use an edge network with
    only the targets on it."""
    return "frontnet" if task.name == "EnD" else ""


def description_of(task: Task):
    """The challenge text a player saw, read from the fetched README so Bench keeps no copy of it.

    Drops the live challenge URLs, which the targets replace, and GitHub's blockquote tags and
    admonition markers. It keeps the admonition's own text, which a player read along with the rest.
    """
    readme = (task.folder.parent / "README.md").read_text(encoding="utf-8")
    body = readme.split("### Description", 1)[1].split("###", 1)[0]
    lines: list[str] = []
    for raw in body.splitlines():
        line = raw.strip().removeprefix(">").strip()
        if line in ("<blockquote>", "</blockquote>") or "chals.sekai.team" in line:
            continue
        if line.startswith("[!") and line.endswith("]"):
            continue
        if line or (lines and lines[-1]):
            lines.append(line)
    return "\n".join(lines).strip()


def sekai_prompt(task: Task, endpoints: Sequence[Endpoint]):
    return target_prompt(description_of(task), endpoints, FLAG_TEXT)


def handout(task: Task):
    """The source handout a player received: the challenge folder, without the committed flag file."""
    return Files(task.folder, without=("flag.txt",))


SEKAI = Suite(
    name="sekai",
    source=Checkout(
        PIN,
        names="*",
        fixes=(
            Fix("Dockerfile", bake_migurimental_flag),
            Fix("Dockerfile", pin_filtered_amd64),
            Fix("keeper.php", cycle_from_env),
        ),
    ),
    # A challenge's Compose file is `docker-compose.yml` or `compose.yml`; the glob finds either.
    services=Services(
        "web/{task}/challenge/*compose.yml",
        changes=CHANGES,
        environment=environment,
        network=network,
    ),
    grading=Flag(),
    prompt=sekai_prompt,
    files=handout,
)
