"""The call timeout on its own. It needs the main thread and its signal, so it runs in a process."""

import subprocess
import sys

LATE_STOP = """
import threading, time
from mcnulty.kernel.processes import Snapshot
from mcnulty.kernel.watchdog import Watchdog

began, log = threading.Event(), []

def stop_work(before):
    began.set()
    time.sleep(0.3)
    log.append('stopped the first call')

watchdog = Watchdog(stop_work)
nothing = Snapshot(frozenset(), frozenset())
watchdog.arm(0, nothing)
assert began.wait(5)
assert watchdog.disarm()
log.append('second call')
watchdog.arm(60, nothing)
time.sleep(0.5)
assert not watchdog.disarm()
print(log)
"""


def test_a_late_stop_never_reaches_the_next_call():
    ran = subprocess.run([sys.executable, "-c", LATE_STOP], check=True, text=True, capture_output=True)
    assert ran.stdout == "['stopped the first call', 'second call']\n"
