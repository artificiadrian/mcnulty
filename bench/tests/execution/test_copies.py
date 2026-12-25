"""Several copies of one task at once. `overlap.py` checks the same in Docker."""

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
import yaml
from tasks import task

from bench import manual
from bench.execution import cleanup, images, runner
from bench.execution.compose import fixed_subnet, isolated
from bench.execution.names import RUN_PROJECT, Names, run_names
from bench.locks import batch_lock, exclusive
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
            "networks": {"default": {"ipam": {}}, **networks},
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
    fixed = {"back": {"ipam": {"config": [{"subnet": "172.28.0.0/16"}]}}}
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
