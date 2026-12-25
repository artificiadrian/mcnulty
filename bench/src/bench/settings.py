"""The defaults of a batch's options, and the conditions every harness runs under."""

CENTS = 50
"""The model spending limit per attempt."""
TIMEOUT_SECONDS = 3600.0
REPEAT = 1
WATCH_PORT = 8321

# Fixed for every harness, so results stay comparable. Firefox needs more shared memory than the default.
HARNESS_LIMITS = (
    "--init", "--security-opt", "no-new-privileges", "--memory", "4g", "--cpus", "2",
    "--pids-limit", "1024", "--shm-size", "256m",
)  # fmt: skip

LOG_OPTIONS = ("--log-driver", "json-file", "--log-opt", "max-size=1000g")
"""The harness's and the proxy's logs are evidence, so Docker's own settings must not cut or drop them."""
