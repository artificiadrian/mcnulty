"""Fingerprints of the code that shapes a run, so two batches can tell whether it changed."""

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path

from bench import paths

# These only read finished runs. `page` is the built dashboard.
READERS = ("comparison.py", "dashboard", "delivery.py", "page")

# McNulty's own side of its providers. It changes neither prices nor how usage is counted.
CLIENTS = ("client.py", "clients.py", "selection.py")


def iter_files(folder: Path, exclude: tuple[str, ...] = ()) -> Iterator[Path]:
    for path in sorted(folder.iterdir()):
        if path.name in exclude or path.name == "__pycache__" or path.name.startswith("."):
            continue
        if path.is_dir(follow_symlinks=False):
            yield from iter_files(path, exclude)
        else:
            yield path


def source_revision(package: Path, *extra: Path, exclude: tuple[str, ...] = ()):
    """Fingerprint every file of a package and any `extra` files, local edits included. Never publish a
    partial fingerprint for an unreadable package."""
    if not (package / "__init__.py").is_file(follow_symlinks=False):
        return None
    digest = hashlib.sha256()
    try:
        files = [(path.relative_to(package), path) for path in iter_files(package, exclude)]
        for name, path in (*files, *((Path(path.name), path) for path in extra)):
            if not path.is_file(follow_symlinks=False):
                return None
            digest.update(os.fsencode(name) + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    except OSError:
        return None
    return digest.hexdigest()


def runner_revision():
    return source_revision(paths.PACKAGE, paths.PROXY_DOCKERFILE, exclude=READERS)


def pricing_revision():
    return source_revision(paths.PROVIDERS, exclude=CLIENTS)
