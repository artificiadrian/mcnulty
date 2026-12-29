"""The gateway through which a harness installs Python packages and checks flags."""

from collections.abc import Mapping
from hashlib import sha256

from bench.docker import docker
from bench.gateway.server import DIGEST_VARIABLE, PORT
from bench.records import frozen
from bench.settings import LOG_OPTIONS

GATEWAY_HOST = "package-index"
INDEX_URL = f"http://{GATEWAY_HOST}:{PORT}/simple/"
INSTALLER_VARIABLES: Mapping[str, str] = frozen(
    # pip needs the last one to accept an index without HTTPS.
    {"UV_DEFAULT_INDEX": INDEX_URL, "PIP_INDEX_URL": INDEX_URL, "PIP_TRUSTED_HOST": GATEWAY_HOST}
)
"""Environment that points uv and pip at the gateway."""


def create_gateway(name: str, *, image: str, flag: str):
    """`flag` is empty for a task without one. The container gets only its digest, because the harness talks
    to it."""
    digest = ("-e", f"{DIGEST_VARIABLE}={sha256(flag.encode()).hexdigest()}") if flag else ()
    _ = docker("create", "--name", name, "--init", *LOG_OPTIONS, "--memory", "512m", *digest, image)
