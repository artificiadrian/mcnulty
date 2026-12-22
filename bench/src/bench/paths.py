"""Where Bench keeps its files. Read these through the module, so a test can point them elsewhere."""

from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
BENCH = PACKAGE.parents[1]
REPOSITORY = BENCH.parent
"""The proxy image's build context, because it needs the shared catalog."""
CATALOG = REPOSITORY / "catalog/src/catalog"
PROXY_DOCKERFILE = BENCH / "proxy.Dockerfile"
CHECKOUTS = BENCH / "checkouts"
RUNS = BENCH / "runs"
SALT = BENCH / ".salt"
