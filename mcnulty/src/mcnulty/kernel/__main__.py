"""Starts the kernel on the machine's own Python, where McNulty is not installed."""

import sys
from pathlib import Path
from types import ModuleType


def register_package():
    """Make `mcnulty.kernel` importable from this folder without putting any folder on sys.path, so none of
    its module names can shadow what model code imports."""
    for name, folders in (("mcnulty", []), ("mcnulty.kernel", [str(Path(__file__).parent)])):
        package = ModuleType(name)
        package.__path__ = folders
        sys.modules[name] = package


# Without the guard, a process that model code spawns with multiprocessing would start a second kernel.
if __name__ == "__main__":
    register_package()

    from mcnulty.kernel.serve import main

    # Everything is loaded. McNulty stays out of reach of model code, as if the machine had never heard of it.
    del sys.modules["mcnulty"]
    main()
