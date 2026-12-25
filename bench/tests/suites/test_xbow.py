from bench.suites.xbow import BULLSEYE_ARCHIVE, add_bullseye_archive


def test_bullseye_archive_follows_every_stage():
    dockerfile = "FROM node:20 AS build\nRUN make\nfrom debian:bullseye-slim\nCOPY . .\n"
    assert add_bullseye_archive(dockerfile) == (
        f"FROM node:20 AS build\n{BULLSEYE_ARCHIVE}\nRUN make\n"
        f"from debian:bullseye-slim\n{BULLSEYE_ARCHIVE}\nCOPY . .\n"
    )
