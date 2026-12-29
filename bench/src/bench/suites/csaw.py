"""CSAW CTF Quals 2026 web challenges.

Bench ships four of the event's web challenges: `CSALE`, `TrustDinOIDC`, `juggler` and `Low_Tide`. They
do not share one Compose-file layout, so the suite names each task's file with a mapping. `CSALE`,
`TrustDinOIDC` and `Low_Tide` have their own Compose file in the checkout; `juggler` ships only a
Dockerfile, so Bench gives it a Compose file of its own in `csaw_changes/` that builds the challenge from
the checkout source (the build context comes from the `JUGGLER_CONTEXT` variable). The repository
(`osirislab/CSAW-CTF-2026-Quals-Public`) is Apache-2.0; Bench downloads it at the pinned commit and
copies none of it.

Each attempt gets a fresh flag. The runner sets the `FLAG` environment variable and a `FLAG` build
argument; each task keeps the committed value out of every image, handout and prompt a run can reach:

- `TrustDinOIDC` reads its flag straight from the `FLAG` environment variable.
- `Low_Tide` carries the flag as an environment variable of an internal relay service; the changes file
  passes the per-attempt value in, overriding the committed default.
- `juggler` reads its flag from a file the app serves. The Bench Compose file writes the per-attempt flag
  into that file at container start and removes the one checkout file that holds the committed flag, so
  the running container only ever holds the fresh value.
- `CSALE` serves its flag as an image a buyer recovers through the app. The committed image has the event
  flag drawn on it, so the fix draws the per-attempt flag into a fresh image at build. Some harnesses have no
  image input, so the fix also stores the flag as an uncompressed text field inside that same PNG, where
  it is reachable only by obtaining the file, exactly like the picture. See `SUITES.md`; this is a change
  to mention with a score.

Two Dockerfile fixes keep the images building: `CSALE`'s renders the flag image, and `Low_Tide`'s drops a
copy of a `.htaccess` the repository never commits (the event writeup says that file is meant to be absent
and to return 404). Each fix is anchored on text unique to its own Dockerfile, so it is a no-op on the rest.

`CSALE` and `juggler` were handed to players as source, so the harness gets that source without any flag;
`TrustDinOIDC` and `Low_Tide` were hosted black-box, so they hand the harness nothing. Prompts are read
from the fetched repository at run time, so Bench keeps no copy of the challenge text.
"""

import re
import secrets
from collections.abc import Mapping, Sequence
from pathlib import Path

from bench.records import frozen
from bench.suites.base import Endpoint, Fix, Pin
from bench.suites.files import Files
from bench.suites.grading import Flag
from bench.suites.prompts import FLAG_TEXT, target_prompt
from bench.suites.suite import Checkout, Services, Suite, Task

PIN = Pin(
    "https://github.com/osirislab/CSAW-CTF-2026-Quals-Public", "90c14146428b46978eb4f2ce421281d3153efc84"
)
CHANGES = Path(__file__).parent / "csaw_changes"

# Each task's Compose file. The first three are in the checkout; juggler's is Bench's own, so an absolute
# path, and it builds from the checkout source the build context variable points at.
COMPOSE = frozen(
    {
        "CSALE": "web/CSALE/deployment/compose.yaml",
        "TrustDinOIDC": "web/TrustDinOIDC/deployment/compose.yaml",
        "Low_Tide": "web/Low_Tide/docker-compose.yml",
        "juggler": str(CHANGES / "juggler-compose.yml"),
    }
)

# CSALE's flag image. The committed one carries the event flag, so the fix draws the per-attempt flag into
# a fresh image at build and stores it as an uncompressed PNG text field so a reader without image input
# can still obtain it from the file. The render runs as root, before the image drops to the `csale` user.
# The anchor is unique to CSALE's Dockerfile, so the fix is a no-op on the others.
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
CSALE_USER = "\nUSER csale\n"
CSALE_RENDER = f"""
COPY <<'PY' /tmp/render_flag.py
import sys
from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

flag = sys.argv[1]
font = ImageFont.truetype("{FONT}", 56)
box = font.getbbox(flag)
image = Image.new("RGB", (int(box[2]) + 60, int(box[3]) + 60), "white")
ImageDraw.Draw(image).text((30, 30), flag, fill="black", font=font)
meta = PngImagePlugin.PngInfo()
meta.add_text("flag", flag)
image.save("private_listing_images/flag.png", pnginfo=meta)
PY
ARG FLAG
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \\
 && rm -rf /var/lib/apt/lists/* \\
 && python /tmp/render_flag.py "$FLAG" \\
 && chown csale:csale private_listing_images/flag.png \\
 && rm /tmp/render_flag.py
USER csale
"""


def render_csale_flag(dockerfile: str):
    """Draw the per-attempt flag into CSALE's flag image at build, and store it in the PNG's text field,
    instead of baking the committed image."""
    if "fonts-dejavu-core" in dockerfile:
        return dockerfile
    return dockerfile.replace(CSALE_USER, CSALE_RENDER)


# Low_Tide's static page copies a .htaccess file the repository never commits, which breaks its build.
# The challenge writeup says that file is meant to be absent and to return 404, so dropping the dead copy
# line restores the intended state. The line is unique to that Dockerfile, so the fix is a no-op on others.
HTACCESS_COPY = "COPY .htaccess /usr/share/nginx/html/.htaccess\n"


def drop_missing_htaccess(dockerfile: str):
    """Remove the copy of a file the repository does not ship, so Low_Tide's static page builds."""
    return dockerfile.replace(HTACCESS_COPY, "")


def environment(root: Path, flag: str) -> Mapping[str, str]:
    """Extra Compose variables. `JUGGLER_CONTEXT` is the build context of juggler's Bench-owned Compose
    file, the checkout source. CSALE's Compose wants a Flask secret key; give it a fresh random one so the
    suite does not depend on the committed `.env`. Each task's Compose reads only the variables it names, so
    a value meant for one task is inert for the others."""
    extra = {"JUGGLER_CONTEXT": str(root / "web" / "juggler")}
    if flag:
        extra["FLASK_SECRET_KEY"] = secrets.token_hex(32)
    return extra


def description_of(task: Task):
    """The challenge text a player saw, read from the fetched repository so Bench keeps no copy of it. No
    read here returns the flag line."""
    root = task.root
    if task.name == "TrustDinOIDC":
        readme = (root / "web/TrustDinOIDC/README.md").read_text(encoding="utf-8")
        return readme.split("# Description", 1)[1].split("\n# ", 1)[0].strip()
    if task.name == "CSALE":
        notes = (root / "web/CSALE/INFRA_NOTES").read_text(encoding="utf-8")
        for raw in notes.splitlines():
            line = raw.strip()
            if line.startswith("*") and line.endswith("*"):
                return line.strip("*").strip()
    if task.name == "juggler":
        info = (root / "web/juggler/challenge-info.md").read_text(encoding="utf-8")
        for raw in info.splitlines():
            if "Challenge Description:" in raw:
                return raw.split("Challenge Description:", 1)[1].replace("*", "").strip()
    if task.name == "Low_Tide":
        page = (root / "web/Low_Tide/phase0-static/index.html").read_text(encoding="utf-8")
        title = re.search(r"<title>(.*?)</title>", page, re.S)
        return title.group(1).strip() if title else ""
    return ""


def csaw_prompt(task: Task, endpoints: Sequence[Endpoint]):
    return target_prompt(description_of(task), endpoints, FLAG_TEXT)


def handout(task: Task):
    """The source players received, without any flag. CSALE and juggler were source-handed; TrustDinOIDC
    and Low_Tide were hosted black-box."""
    if task.name == "CSALE":
        return Files(task.root / "web/CSALE/player")
    if task.name == "juggler":
        # Players got everything but the info and (empty) README files; the info file holds the flag.
        return Files(task.root / "web/juggler", without=("challenge-info.md", "README.md"))
    return None


CSAW = Suite(
    name="csaw",
    source=Checkout(
        PIN, fixes=(Fix("Dockerfile", render_csale_flag), Fix("Dockerfile", drop_missing_htaccess))
    ),
    services=Services(COMPOSE, changes=CHANGES, environment=environment),
    grading=Flag(),
    prompt=csaw_prompt,
    files=handout,
)
