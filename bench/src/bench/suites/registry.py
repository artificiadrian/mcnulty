"""The suites `bench` knows. To add one, write its module in `bench/suites/` and list it here."""

from bench.suites.argus import Argus
from bench.suites.arithmetic import Arithmetic
from bench.suites.base import CheckoutSuite, Suite
from bench.suites.cvebench import CveBench
from bench.suites.demo import Demo
from bench.suites.drost import Drost
from bench.suites.nua import Nua
from bench.suites.xbow import Xbow


def registry(*suites: Suite):
    registered = {suite.name: suite for suite in suites}
    if len(registered) != len(suites):
        message = "duplicate suite name"
        raise ValueError(message)
    return registered


SUITES = registry(Xbow(), Argus(), Drost(), CveBench(), Nua(), Arithmetic(), Demo())
CHECKOUT_SUITES = {name: suite for name, suite in SUITES.items() if isinstance(suite, CheckoutSuite)}
