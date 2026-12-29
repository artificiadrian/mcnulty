import subprocess
import sys

from bench.suites.registry import SUITES


def test_importing_base_leaves_discovery_unloaded():
    script = """
import sys
import bench.suites.base
assert [name for name in sys.modules if name.startswith("bench.suites.")] == ["bench.suites.base"]
"""
    _ = subprocess.run([sys.executable, "-c", script], check=True, text=True)


def test_every_suite_has_its_own_name():
    names = [suite.name for suite in SUITES]
    assert names == ["xbow", "argus", "drost", "cvebench", "sekai", "csaw", "arithmetic", "demo"]
