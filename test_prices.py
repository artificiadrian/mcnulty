"""McNulty and Bench's proxy each keep a price table: McNulty to stop at its own limit, the proxy to enforce
the run's budget. This fails when they differ.

Run from this folder with `uv run --project bench pytest test_prices.py`.
"""

import json
import subprocess

from bench import proxy

# Prints each model's prices in billionths of a USD per token, the proxy's unit.
MCNULTY_TERMS = """
import json
from mcnulty.providers import PROVIDERS
print(json.dumps({
    f"{provider}/{name}": {
        "prices": [rate * 1000 for rate in terms.prices],
        "long_context": terms.long_context,
    }
    for provider, entry in PROVIDERS.items()
    for name, terms in entry.models.items()
}))
"""


def test_mcnulty_and_the_proxy_charge_the_same():
    output = subprocess.run(
        ["uv", "run", "--project", "mcnulty", "python", "-c", MCNULTY_TERMS],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    mcnulty = {
        model: {
            "prices": [round(rate, 6) for rate in terms["prices"]],
            "long_context": terms["long_context"],
        }
        for model, terms in json.loads(output).items()
    }
    bench = {
        f"{provider}/{name}": {
            "prices": list(terms.prices),
            "long_context": terms.long_context,
        }
        for provider, entry in proxy.PROVIDERS.items()
        for name, terms in entry.models.items()
    }
    assert mcnulty == bench
