"""The suites `bench` knows. To add one, write its record in `bench/suites/` and list it here. Only an entry
point reads this, and passes on what it needs."""

from bench.suites.argus import ARGUS
from bench.suites.arithmetic import ARITHMETIC
from bench.suites.csaw import CSAW
from bench.suites.cvebench import CVEBENCH
from bench.suites.demo import DEMO
from bench.suites.drost import DROST
from bench.suites.sekai import SEKAI
from bench.suites.xbow import XBOW

SUITES = (XBOW, ARGUS, DROST, CVEBENCH, SEKAI, CSAW, ARITHMETIC, DEMO)
