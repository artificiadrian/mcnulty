import subprocess
import sys


def test_importing_base_leaves_discovery_unloaded():
    script = """
import sys
import bench.suites.base
assert [name for name in sys.modules if name.startswith("bench.suites.")] == ["bench.suites.base"]
"""
    _ = subprocess.run([sys.executable, "-c", script], check=True, text=True)
