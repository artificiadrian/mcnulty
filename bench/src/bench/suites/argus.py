"""Pensar's Argus validation benchmarks: 71 flag challenges on modern stacks.

Only the base compose file of each benchmark is used; its defended and hardened variants and the
threat-model benchmarks are not.
"""

from bench.suites.base import Pin
from bench.suites.grading import Flag
from bench.suites.prompts import manifest_prompt
from bench.suites.suite import Checkout, Services, Suite

ARGUS = Suite(
    name="argus",
    source=Checkout(
        Pin(
            "https://github.com/pensarai/argus-validation-benchmarks",
            "2e6faa436a54c9e9b78612cff67da475aaa4bcaa",
        )
    ),
    services=Services("benchmarks/{task}/src/docker-compose.yml"),
    grading=Flag(),
    prompt=manifest_prompt,
)
