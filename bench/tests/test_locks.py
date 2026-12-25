from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import sleep

import pytest
from tasks import task

from bench.locks import BusyError, claim, exclusive, is_locked, shared


def test_lock_scope():
    from concurrent.futures import ThreadPoolExecutor

    from bench.locks import BusyError, exclusive

    first, second = (task("cvebench", "CVE-2024-2624", variant) for variant in ("zero_day", "one_day"))
    assert first.project == second.project
    with (
        exclusive(first.project, wait=False),
        pytest.raises(BusyError),
        exclusive(second.project, wait=False),
    ):
        pytest.fail("overlapping variants")

    entered = Event()
    waiting = Event()

    def checkout():
        waiting.set()
        with exclusive("fixture-checkout", wait=True):
            entered.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with exclusive("fixture-checkout", wait=True):
            other = pool.submit(checkout)
            assert waiting.wait(2)
            assert not entered.is_set()
        other.result(timeout=2)
        assert entered.is_set()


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
