"""Several copies of one task at once. `test_overlap.py` checks the same in Docker."""

import logging
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import sleep
from typing import BinaryIO

import pytest
import yaml
from tasks import task

from bench import manual
from bench.execution import cleanup, compose, images, runner
from bench.execution.compose import fixed_subnet, isolated
from bench.execution.evidence import Failures
from bench.execution.names import RUN_PROJECT, Names, run_names
from bench.locks import BusyError, batch_lock, claim, exclusive, is_locked, shared
from bench.suites.base import ComposeConfig

SAMPLE = task("arithmetic", "product")
RUN = "bench-arithmetic-product-run-0123abcd"


def config(root: Path, **networks: object):
    """Two services that share a writable folder. One also has a fixed name and a writable file."""
    (root / "logs").mkdir()
    _ = (root / "logs/.gitkeep").write_text("")
    _ = (root / "init$1.sql").write_text("select 1")
    logs = {"type": "bind", "source": str(root / "logs")}
    script = {"type": "bind", "source": str(root / "init$1.sql"), "target": "/init.sql"}
    kept = [
        {"type": "bind", "source": str(root), "target": "/all", "read_only": True},
        {"type": "volume", "source": "data", "target": "/data"},
    ]
    return ComposeConfig.model_validate(
        {
            "services": {
                "db": {
                    "container_name": "fixed",
                    "networks": {"default": None},
                    "volumes": [logs | {"target": "/evidence"}, script, *kept],
                },
                "web": {"volumes": [logs | {"target": "/logs"}, *kept]},
            },
            "networks": {"default": {"name": "x_default", "ipam": {}}, **networks},
        }
    )


def test_the_override_keeps_writes_off_the_host(tmp_path: Path):
    text = isolated(config(tmp_path)).replace("!reset ", "")
    override = yaml.safe_load(text)
    db, web = override["services"]["db"], override["services"]["web"]
    assert db["container_name"] is None
    assert db["networks"] == {"default": {"aliases": ["fixed"]}}
    evidence, script = db["volumes"]
    assert (evidence["type"], evidence["target"]) == ("volume", "/evidence")
    assert script["read_only"] is True
    assert script["source"].endswith("/init$$1.sql")
    assert web.keys() == {"ports", "volumes"}
    [logs] = web["volumes"]
    assert logs["source"] == evidence["source"]
    assert list(override["volumes"]) == [logs["source"]]


def test_only_a_fixed_subnet_needs_a_run_alone(tmp_path: Path):
    assert not fixed_subnet(config(tmp_path))
    fixed = {"back": {"name": "x_back", "ipam": {"config": [{"subnet": "172.28.0.0/16"}]}}}
    assert fixed_subnet(ComposeConfig.model_validate({"services": {}, "networks": fixed}))


def test_every_run_has_its_own_names():
    first, second = run_names(SAMPLE), run_names(SAMPLE)
    assert first != second
    for name in (first.edge, first.model, first.harness, first.proxy, first.recorder):
        assert (match := RUN_PROJECT.match(name))
        assert match[0] == first.project


def test_a_run_that_cannot_share_waits(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    monkeypatch.setattr(runner, "inventory", lambda _names: {"container": []})
    entered = Event()

    def wait():
        with runner.alone(SAMPLE):
            entered.set()

    with ThreadPoolExecutor(max_workers=1) as pool, caplog.at_level(logging.INFO):
        with exclusive(SAMPLE.project, wait=False):
            waiting = pool.submit(wait)
            assert not entered.wait(0.3)
        waiting.result(timeout=5)
    assert entered.is_set()
    assert "waiting for another run of the task" in caplog.text


def test_a_copy_started_by_hand_keeps_its_subnet(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(runner, "inventory", lambda _names: {"container": ["web"]})
    with pytest.raises(RuntimeError, match="bench down arithmetic/product"), runner.alone(SAMPLE):
        pytest.fail("both would ask for the same addresses")


def test_a_missing_folder_arrives_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    mount = {"type": "bind", "source": str(tmp_path / "uploads"), "target": "/app/uploads"}
    compose_file = ComposeConfig.model_validate({"services": {"web": {"volumes": [mount]}}})
    copied: list[tarfile.TarInfo] = []

    def docker(*args: str, stdin: BinaryIO | None = None, **_kwargs: object):
        if args[0] == "cp":
            with tarfile.open(fileobj=stdin) as archive:
                copied.extend(archive)
        return "container"

    monkeypatch.setattr(compose, "docker", docker)
    compose.fill_volumes(("compose",), compose_file, {})
    [folder] = copied
    assert (folder.name, folder.isdir(), folder.mode) == ("app/uploads", True, 0o777)


def test_a_ctrl_c_during_cleanup_does_not_stop_it(monkeypatch: pytest.MonkeyPatch):
    calls: list[Names] = []

    def down(names: Names):
        calls.append(names)
        if len(calls) == 1:
            raise KeyboardInterrupt
        return list[str]()

    monkeypatch.setattr(runner, "down", down)
    failures = Failures()
    runner.clean_up(Names(RUN), failures)
    assert len(calls) == 2
    assert (failures.cancelled, failures.details) == (True, [])


def test_readers_do_not_lock_out_anyone():
    def take():
        with claim("batch"):
            return is_locked("batch")

    with ThreadPoolExecutor(max_workers=1) as pool:
        with shared("batch"):
            assert not is_locked("batch")
            with pytest.raises(BusyError), exclusive("batch", wait=False):
                pytest.fail("a reader holds it")
            taking = pool.submit(take)
            sleep(0.1)
            assert not taking.done()
        assert taking.result(timeout=5)


@pytest.fixture
def removed(monkeypatch: pytest.MonkeyPatch):
    """The projects and image tags that were removed, while Docker lists what one run and two batches left."""
    gone: list[str] = []

    def listing(*args: str, **_kwargs: object):
        return f"{RUN}-web-1\nunrelated\n" if args[0] == "ps" else ""

    def down(names: Names):
        gone.append(names.project)
        return list[str]()

    monkeypatch.setattr(cleanup, "docker", listing)
    monkeypatch.setattr(images, "docker", lambda *_args, **_kwargs: "latest\nlive\ndead\n")
    monkeypatch.setattr(images, "quiet", lambda *args: gone.append(args[-1]))
    monkeypatch.setattr(cleanup, "down", down)
    monkeypatch.setattr(manual, "down", down)
    return gone


def test_the_next_batch_removes_only_what_dead_ones_left(removed: list[str]):
    tags = [f"{image}:dead" for image in (images.PROXY_IMAGE, images.RECORDER_IMAGE)]
    with exclusive(batch_lock(Path("live")), wait=False):
        with exclusive(RUN, wait=False):
            cleanup.sweep()
        assert removed == tags
        removed.clear()
        assert manual.remove([SAMPLE])
    assert removed == [RUN, *tags, SAMPLE.project]
