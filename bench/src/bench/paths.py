"""Where Bench keeps its files. Read these through the module, so a test can point them elsewhere."""

from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
BENCH = PACKAGE.parents[1]
REPOSITORY = BENCH.parent
"""The proxy image's build context, because it needs McNulty's provider records."""
PROVIDERS = REPOSITORY / "mcnulty/src/mcnulty/providers"
PROXY_DOCKERFILE = BENCH / "proxy.Dockerfile"
CHECKOUTS = BENCH / "checkouts"
RUNS = BENCH / "runs"
LOCKS = Path.home() / ".cache/mcnulty-bench/locks"
"""The same for every checkout of this repository, because Docker names are too."""
SALT = BENCH / ".salt"
PRIVATE = BENCH / "private.json"
"""Names the repository of the private tasks, on machines that have them."""
