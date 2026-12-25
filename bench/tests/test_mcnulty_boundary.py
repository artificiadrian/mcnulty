"""Bench measures any harness image, so it reads McNulty's provider records and none of its agent."""

import ast
import subprocess
import sys
from pathlib import Path

from mcnulty.providers.registry import PROVIDERS

from bench import paths
from bench.execution import images

RECORDS = {f"mcnulty.providers.{name}" for name in ("base", "registry")}
ACCESS = "mcnulty.providers.access"


def test_bench_imports_only_the_provider_records():
    found: set[str] = set()
    for path in paths.PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module)
            elif isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
    assert {name for name in found if name.partition(".")[0] == "mcnulty"} == RECORDS | {ACCESS}


def importers(name: str):
    """The Bench modules that import `name`, relative to the package."""
    return {
        str(path.relative_to(paths.PACKAGE))
        for path in paths.PACKAGE.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_bytes()))
        if isinstance(node, ast.ImportFrom) and any(alias.name == name for alias in node.names)
    }


def test_only_the_entry_points_read_the_registries():
    """Everything below them receives the suites and providers it needs as arguments."""
    assert importers("SUITES") == {"cli.py"}
    assert importers("PROVIDERS") == {"cli.py", "proxy/server.py"}


def test_the_records_load_no_sdk_and_no_agent():
    """The proxy imports them beside the provider key."""
    script = "import sys, bench.proxy.server; print(*sys.modules)"
    loaded = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout.split()
    assert not {"openai", "httpx", "httpx2"} & set(loaded)
    ours = {name for name in loaded if name.partition(".")[0] == "mcnulty"}
    folders = {f"mcnulty.providers.{provider.name}" for provider in PROVIDERS}
    providers = folders | {f"{folder}.provider" for folder in folders}
    assert ours == {"mcnulty", "mcnulty.providers"} | RECORDS | providers


def test_build_contexts_and_import_boundaries():
    from mcnulty.providers.base import Api

    from bench.capture.model_events import REPLIES, REQUESTS

    root = Path(__file__).resolve().parents[2]
    assert root == paths.REPOSITORY
    assert (root / "bench/proxy.Dockerfile").is_file()
    assert root / "bench/src/bench/recorder" == images.RECORDER_FOLDER
    assert (images.RECORDER_FOLDER / "Dockerfile").is_file()
    assert set(REQUESTS) == set(REPLIES) == set(Api)
    script = """
import sys
import bench.capture.events
assert not {'bench.capture.timeline', 'bench.capture.model_events', 'bench.proxy.server'} & sys.modules.keys()
"""
    _ = subprocess.run([sys.executable, "-c", script], check=True, text=True)
