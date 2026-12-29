"""Bench's own code and prices as a batch records them, so a later reader sees what changed."""

import hashlib
import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from mcnulty.providers.base import Provider

from bench.checkouts import checkout_revision, git
from bench.records import frozen
from bench.saved.batches import Version

# These only read finished runs or show what happens. `page` is the built dashboard.
READERS = ("analysis", "conversion", "dashboard", "page", "terminal")

# McNulty's own side of its providers. Bench uses the rest, to price replies and to give the harness its
# model access.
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
    """Fingerprint every file of a package and any `extra` files, local edits included."""
    digest = hashlib.sha256()
    files = [(path.relative_to(package), path) for path in iter_files(package, exclude)]
    for name, path in (*files, *((Path(path.name), path) for path in extra)):
        digest.update(os.fsencode(name) + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class Code:
    version: Version
    patch: str
    """The uncommitted changes as a Git patch, or empty."""


def uncommitted(repository: Path, commit: str, folders: Iterable[Path]):
    """Changes and new files since the commit. Git compares through an index of its own, so the real one,
    which may hold a commit in progress, stays as it is."""
    # Hidden files and folders, such as an editor's, are not part of the code. `source_revision` skips them
    # too.
    hidden = (":(exclude,glob)**/.*", ":(exclude,glob)**/.*/**")
    names = [*(str(folder.relative_to(repository)) for folder in folders), *hidden]
    with TemporaryDirectory() as scratch:
        index = {"GIT_INDEX_FILE": f"{scratch}/index"}
        _ = git(repository, "read-tree", commit, env=index)
        _ = git(repository, "add", "--intent-to-add", "--", *names, env=index)
        # Unlike `git diff`, this ignores the user's settings, some of which make a patch nobody can apply.
        return git(repository, "diff-index", "--binary", commit, "--", *names, env=index)


def read_code(
    repository: Path, package: Path, dockerfile: Path, pricing: Path, providers: Iterable[Provider]
):
    commit = checkout_revision(repository)
    patch = uncommitted(repository, commit, (package, dockerfile, pricing)) if commit else ""
    prices = {
        f"{provider.name}/{model.name}": model.pricing for provider in providers for model in provider.models
    }
    digest = source_revision(package, dockerfile, *iter_files(pricing, CLIENTS), exclude=READERS)
    return Code(Version(commit, bool(patch), digest, frozen(prices), flag_check=True), patch)


def save_patch(run_dir: Path, code: Code):
    if code.patch:
        path = run_dir / code.version.patch_name
        _ = path.write_text(code.patch, encoding="utf-8", errors="surrogateescape", newline="")
