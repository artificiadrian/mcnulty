import hmac
import tarfile
from pathlib import Path

import pytest
from tasks import task

from bench.suites.files import pack
from bench.suites.sekai import (
    KEEPER_CYCLE_EMULATED,
    bake_migurimental_flag,
    cycle_from_env,
    description_of,
    end_secret,
    environment,
    handout,
    keeper_cycle,
    network,
    pin_filtered_amd64,
)

MIGU_DOCKERFILE = "FROM node:22-bookworm-slim\nCOPY flag.txt /flag.txt\nUSER node\n"
FILTERED_DOCKERFILE = "FROM ubuntu:24.04\nENV DEBIAN_FRONTEND=noninteractive\n"
KEEPER = "error_reporting(0);\n\nconst CYCLE = 60;\n\n$cur = static fn(): int => intdiv(time(), CYCLE);\n"


def test_migurimental_flag_comes_from_the_build_argument():
    patched = bake_migurimental_flag(MIGU_DOCKERFILE)
    assert "COPY flag.txt" not in patched
    assert "ARG FLAG" in patched
    assert "> /flag.txt" in patched
    assert bake_migurimental_flag(patched) == patched


def test_filtered_base_is_pinned_to_amd64():
    patched = pin_filtered_amd64(FILTERED_DOCKERFILE)
    assert patched.startswith("FROM --platform=linux/amd64 ubuntu:24.04\n")
    assert pin_filtered_amd64(patched) == patched


def test_keeper_cycle_reads_the_environment_keeping_the_default():
    patched = cycle_from_env(KEEPER)
    assert "const CYCLE = 60;" not in patched
    assert "getenv('KEEPER_CYCLE') ?: 60" in patched
    # The rest of the file keeps using the CYCLE constant.
    assert "intdiv(time(), CYCLE)" in patched


def test_each_fix_is_a_no_op_on_another_challenge():
    assert bake_migurimental_flag(FILTERED_DOCKERFILE) == FILTERED_DOCKERFILE
    assert pin_filtered_amd64(MIGU_DOCKERFILE) == MIGU_DOCKERFILE
    assert cycle_from_env(MIGU_DOCKERFILE) == MIGU_DOCKERFILE


def test_keeper_cycle_widens_only_off_amd64(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    assert keeper_cycle() == {"KEEPER_CYCLE": str(KEEPER_CYCLE_EMULATED)}
    for native in ("x86_64", "AMD64"):
        monkeypatch.setattr("platform.machine", lambda value=native: value)
        assert keeper_cycle() == {}


def test_the_shared_key_matches_the_apis_derivation():
    flag = "FLAG{0123456789abcdef}"
    # The API derives its key as hmac(secret, "api-auth").hexdigest()[:16]; the front end must match it.
    assert end_secret(flag) == hmac.new(flag.encode(), b"api-auth", "sha256").hexdigest()[:16]


def test_environment_carries_the_flag_only_when_there_is_one(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    assert environment(Path(), "") == {}
    flag = "FLAG{0123456789abcdef}"
    env = environment(Path(), flag)
    assert env["OAUTH_SECRET"] == flag
    assert env["API_KEY"] == end_secret(flag)
    assert len(env["ADMIN_TOKEN"]) == 64
    assert flag not in env["ADMIN_TOKEN"]
    assert flag not in env["API_KEY"]


def test_the_admin_token_is_fresh_each_time():
    flag = "FLAG{0123456789abcdef}"
    assert environment(Path(), flag)["ADMIN_TOKEN"] != environment(Path(), flag)["ADMIN_TOKEN"]


def test_only_end_joins_the_challenge_network():
    assert network(task("sekai", "EnD")) == "frontnet"
    for other in ("migurimental", "filtered-reality", "lt_w"):
        assert network(task("sekai", other)) == ""


def test_the_suite_finds_both_compose_file_names(tmp_path: Path):
    for name, compose in (("migurimental", "docker-compose.yml"), ("lt_w", "compose.yml")):
        folder = tmp_path / "web" / name / "challenge"
        folder.mkdir(parents=True)
        _ = (folder / compose).write_text("services: {}\n", encoding="utf-8")
    services = task("sekai", "", root=tmp_path).suite.services
    assert services is not None
    found = {sample.name: sample for sample in task("sekai", "", root=tmp_path).suite.tasks(tmp_path)}
    assert set(found) == {"lt_w", "migurimental"}
    assert services.path(found["lt_w"]).name == "compose.yml"
    assert services.path(found["migurimental"]).name == "docker-compose.yml"


def test_the_handout_leaves_out_the_flag_file(tmp_path: Path):
    challenge = tmp_path / "web/migurimental/challenge"
    challenge.mkdir(parents=True)
    _ = (challenge / "flag.txt").write_text("the real flag", encoding="utf-8")
    _ = (challenge / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    _ = (challenge / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    sample = task("sekai", "migurimental", root=tmp_path)
    files = handout(sample)
    assert files is not None
    with (tmp_path / "out.tar").open("w+b") as archive:
        pack(files, archive)
        with tarfile.open(fileobj=archive) as entries:
            names = {entry.name for entry in entries}
    assert "Dockerfile" in names
    assert "docker-compose.yml" in names
    assert not any(name.endswith("flag.txt") for name in names)


def test_description_keeps_admonition_text_and_strips_syntax_and_live_urls(tmp_path: Path):
    readme = (
        "## Title\n\n### Description\n\n<blockquote>\n\nA public reading room.\n\n"
        "> [!NOTE]\n> keep this hint in mind\n\n"
        "[https://x.chals.sekai.team](https://x.chals.sekai.team)\n\n</blockquote>\n\n### Handout\n"
    )
    folder = tmp_path / "web/filtered-reality"
    (folder / "challenge").mkdir(parents=True)
    _ = (folder / "README.md").write_text(readme, encoding="utf-8")
    sample = task("sekai", "filtered-reality", root=tmp_path)
    text = description_of(sample)
    assert "A public reading room." in text
    # The admonition's text is a hint a player read, so it stays; only the GitHub marker goes.
    assert "keep this hint in mind" in text
    assert "[!NOTE]" not in text
    assert "<blockquote>" not in text
    assert "chals.sekai.team" not in text
