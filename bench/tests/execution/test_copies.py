"""Several copies of one task at once. `overlap.py` checks the same in Docker."""

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
import yaml
from tasks import task

from bench import manual
from bench.execution import resources, runner
from bench.execution.evidence import Failures
from bench.execution.resources import Names, isolated, run_names, shared_state
from bench.locks import exclusive, lock_path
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


def test_only_fixed_subnets_and_folders_with_files_need_a_run_alone(tmp_path: Path):
    plain = config(tmp_path)
    assert shared_state(plain) == ""
    fixed = {"back": {"ipam": {"config": [{"subnet": "172.28.0.0/16"}]}}}
    networks = ComposeConfig.model_validate({"services": {}, "networks": fixed})
    assert shared_state(networks) == "network back has a fixed subnet"
    _ = (tmp_path / "logs/index.php").write_text("site")
    assert "service db can write" in shared_state(plain)
    assert "/evidence" not in isolated(plain)


def test_every_run_has_its_own_names():
    first, second = run_names(SAMPLE), run_names(SAMPLE)
    assert first != second
    for name in (first.edge, first.model, first.harness, first.proxy, first.recorder):
        assert (match := resources.RUN_PROJECT.match(name))
        assert match[0] == first.project


def test_a_run_that_cannot_share_waits(caplog: pytest.LogCaptureFixture):
    entered = Event()

    def wait():
        with runner.alone(SAMPLE, "a reason", Failures()):
            entered.set()

    with ThreadPoolExecutor(max_workers=1) as pool, caplog.at_level(logging.INFO):
        with exclusive(SAMPLE.project, wait=False):
            waiting = pool.submit(wait)
            assert not entered.wait(0.3)
        waiting.result(timeout=5)
    assert entered.is_set()
    assert "waiting for another run of the task, because a reason" in caplog.text


@pytest.fixture
def removed(monkeypatch: pytest.MonkeyPatch):
    """The projects that were removed, while Docker lists what one run left."""
    projects: list[str] = []

    def docker(*args: str, **_kwargs: object):
        return f"{RUN}-web-1\nunrelated\n" if args[0] == "ps" else ""

    def down(names: Names):
        projects.append(names.project)
        return list[str]()

    monkeypatch.setattr(resources, "docker", docker)
    monkeypatch.setattr(resources, "down", down)
    monkeypatch.setattr(manual, "down", down)
    return projects


def test_the_next_batch_removes_a_killed_run(removed: list[str]):
    lock_path(RUN).touch()
    resources.sweep()
    assert removed == [RUN]
    assert not lock_path(RUN).exists()


def test_a_live_run_stays(removed: list[str], capsys: pytest.CaptureFixture[str]):
    with exclusive(RUN, wait=False):
        resources.sweep()
        assert not removed
        assert not manual.remove([SAMPLE])
    assert removed == [SAMPLE.project]
    assert "is active" in capsys.readouterr().err


def test_a_run_of_unknown_state_stays_until_asked(removed: list[str], caplog: pytest.LogCaptureFixture):
    """Its owner may keep its locks in another temporary folder."""
    resources.sweep()
    assert not removed
    assert "`bench down` removes it" in caplog.text
    assert manual.remove([SAMPLE])
    assert removed == [SAMPLE.project, RUN]
