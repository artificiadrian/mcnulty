import pytest

from bench.suites.argus import MINIO_IMAGES, pin_amd64_stages, replace_minio


@pytest.mark.parametrize(
    ("line", "image"),
    [
        ("    image: minio/minio:latest\n", "minio"),
        ("    image: minio/minio\n", "minio"),
        ('    image: "minio/mc:RELEASE.2024-01-01T00-00-00Z"\n', "mc"),
    ],
)
def test_minio_images_come_from_the_fork(line: str, image: str):
    patched = replace_minio(line)
    assert MINIO_IMAGES[image] in patched
    assert " minio/" not in patched
    assert patched.count('"') == line.count('"')
    assert replace_minio(patched) == patched


@pytest.mark.parametrize("line", ["    image: example/minio/minio:1\n", "    image: postgres:16\n"])
def test_other_images_stay(line: str):
    assert replace_minio(line) == line


def test_only_amd64_only_stages_are_pinned():
    dockerfile = (
        "FROM maven:3-eclipse-temurin-17 AS build\n"
        "FROM eclipse-temurin:17-jre-alpine\n"
        "FROM eclipse-temurin:21-jre-alpine\n"
    )
    patched = pin_amd64_stages(dockerfile)
    assert patched == dockerfile.replace(
        "FROM eclipse-temurin:17", "FROM --platform=linux/amd64 eclipse-temurin:17"
    )
    assert pin_amd64_stages(patched) == patched
