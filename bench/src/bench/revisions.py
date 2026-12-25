"""Fingerprints of the code that shapes a run, so two batches can tell whether it changed."""

import hashlib
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

# These only read finished runs. `page` is the built dashboard.
READERS = ("comparison.py", "conditions.py", "dashboard", "delivery.py", "page")

# McNulty's own side of its providers. It changes neither prices nor how usage is counted.
CLIENTS = ("access.py", "client.py", "clients.py", "selection.py")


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


@dataclass(frozen=True, slots=True)
class CodeRevisions:
    """Fingerprints of the code that runs a batch. None means a file was unreadable."""

    runner: str | None
    pricing: str | None


def code_revisions(package: Path, proxy_dockerfile: Path, providers: Path):
    return CodeRevisions(
        runner=source_revision(package, proxy_dockerfile, exclude=READERS),
        pricing=source_revision(providers, exclude=CLIENTS),
    )
