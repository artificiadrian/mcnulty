"""The suites `bench` knows. To add one, write its record in `bench/suites/` and list it here."""

from bench.suites.argus import ARGUS
from bench.suites.arithmetic import ARITHMETIC
from bench.suites.cvebench import CVEBENCH
from bench.suites.demo import DEMO
from bench.suites.drost import DROST
from bench.suites.nua import NUA
from bench.suites.suite import Checkout, Suite
from bench.suites.xbow import XBOW


def registry(*suites: Suite):
    registered = {suite.name: suite for suite in suites}
    if len(registered) != len(suites):
        message = "duplicate suite name"
        raise ValueError(message)
    return registered


SUITES = registry(XBOW, ARGUS, DROST, CVEBENCH, NUA, ARITHMETIC, DEMO)
PINS = {name: suite.source.pin for name, suite in SUITES.items() if isinstance(suite.source, Checkout)}
