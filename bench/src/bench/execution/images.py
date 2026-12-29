"""Bench's own images, and the tags that keep a batch's images while it needs them."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from bench import paths
from bench.docker import CLEANUP_SECONDS, DockerError, docker, quiet
from bench.locks import batch_lock, is_locked

PROXY_IMAGE = "bench-proxy"
RECORDER_IMAGE = "bench-recorder"
RECORDER_FOLDER = paths.PACKAGE / "recorder"
GATEWAY_IMAGE = "bench-gateway"
GATEWAY_FOLDER = paths.PACKAGE / "gateway"
OWN_IMAGES = (PROXY_IMAGE, RECORDER_IMAGE, GATEWAY_IMAGE)
HARNESS_IMAGE = "bench-harness"


@dataclass(frozen=True, slots=True, kw_only=True)
class Images:
    """Image IDs stay fixed even if another build moves a tag between attempts."""

    harness: str
    recorder: str
    proxy: str
    gateway: str


def build_image(tag: str, *args: str):
    image = docker("build", "-q", "-t", tag, *args, timeout=None).strip()
    if not image:
        message = f"docker build returned no image ID for {tag}"
        raise DockerError(message)
    return image


def build_proxy(tag: str = "latest"):
    return build_image(f"{PROXY_IMAGE}:{tag}", "-f", str(paths.PROXY_DOCKERFILE), str(paths.REPOSITORY))


@contextmanager
def batch_images(harness: str, batch: str):
    """Find the harness and build the rest, all under tags of the batch's own. Building a tag again deletes
    the image it named before, so batches that share a tag would delete each other's. The harness's tag stays
    until `release_harness`, so a stopped batch can continue."""
    try:
        details = docker("image", "inspect", "--format", "{{.Id}} {{len .RepoTags}}", "--", harness)
        image, tags = details.split()
    except DockerError, ValueError:
        message = f"Docker has no image {harness}. Build or pull it first"
        raise DockerError(message) from None
    try:
        images = Images(
            harness=image,
            recorder=build_image(f"{RECORDER_IMAGE}:{batch}", str(RECORDER_FOLDER)),
            proxy=build_proxy(batch),
            gateway=build_image(f"{GATEWAY_IMAGE}:{batch}", str(GATEWAY_FOLDER)),
        )
        # A rebuild cannot delete an image without a tag, and removing its only tag would delete it.
        if tags != "0":
            _ = docker("tag", image, f"{HARNESS_IMAGE}:{batch}")
        yield images
    finally:
        quiet("image", "rm", *(f"{name}:{batch}" for name in OWN_IMAGES))


def release_harness(batch: str):
    """Remove the batch's tag, and with it an image that has no other tag or container."""
    quiet("image", "rm", f"{HARNESS_IMAGE}:{batch}")


def release_dead_tags():
    """Remove the tags of Bench's own images from batches that were killed."""
    for repository in OWN_IMAGES:
        for tag in docker("image", "ls", "--format", "{{.Tag}}", repository, timeout=CLEANUP_SECONDS).split():
            if tag != "latest" and not is_locked(batch_lock(Path(tag))):
                quiet("image", "rm", f"{repository}:{tag}")
