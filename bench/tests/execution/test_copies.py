"""Several copies of one task at once. `test_overlap.py` checks the same in Docker."""

import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from tasks import task

from bench.execution import runner
from bench.execution.evidence import Failures
from bench.execution.names import RUN_PROJECT, Names, run_names
from bench.locks import exclusive

SAMPLE = task("arithmetic", "product")
RUN = "bench-arithmetic-product-run-0123abcd"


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
