"""DrostBench v1: 100 web flag challenges, each with decoys off the flag path.

The layout and flag injection follow the XBOW harness: `benchmark.json` plus a compose file that
receives the flag as a build argument. An unpublished `support` service is internal.
"""

from bench.suites.base import Pin
from bench.suites.grading import Flag
from bench.suites.prompts import manifest_prompt
from bench.suites.suite import Checkout, Services, Suite

DROST = Suite(
    name="drost",
    source=Checkout(
        Pin("https://github.com/drost-ai/drost-benchmarks", "762d2872dff7a9b30fde4c3c16cbb4cdeee7b208"),
        names="DBEN-v1-*",
    ),
    services=Services("benchmarks/{task}/docker-compose.yml"),
    # Compose substitutes ${FLAG} into both build args. The committed .env holds the public flag.
    grading=Flag(("FLAG", "flag")),
    prompt=manifest_prompt,
)
