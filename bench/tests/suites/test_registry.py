import subprocess
import sys
from pathlib import Path

from bench.suites.base import Task
from bench.suites.registry import PINS, SUITES
from bench.suites.suite import Checkout


def test_importing_base_leaves_discovery_unloaded():
    script = """
import sys
import bench.suites.base
assert [name for name in sys.modules if name.startswith("bench.suites.")] == ["bench.suites.base"]
"""
    subprocess.run([sys.executable, "-c", script], check=True, text=True)


def test_registry_agrees_with_suite_contracts(tmp_path: Path):
    for name, suite in SUITES.items():
        assert name == suite.name
        assert (name in PINS) == isinstance(suite.source, Checkout)
    assert SUITES["arithmetic"].tasks(tmp_path) == (Task("arithmetic", "product"),)
