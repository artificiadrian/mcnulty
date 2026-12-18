"""The suites `bench` knows. To add one, write its module in `bench/suites/` and list it here."""

from bench.suite import ComposeSuite, Suite
from bench.suites.argus import Argus
from bench.suites.arithmetic import Arithmetic
from bench.suites.cvebench import CveBench
from bench.suites.nua import Nua
from bench.suites.xbow import Xbow

SUITES: dict[str, Suite] = {suite.name: suite for suite in (Xbow(), Argus(), CveBench(), Nua(), Arithmetic())}
CHECKOUT_SUITES = {name: suite for name, suite in SUITES.items() if isinstance(suite, ComposeSuite)}
