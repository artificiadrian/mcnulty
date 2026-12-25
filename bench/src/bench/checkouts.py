"""The suites' git checkouts: fetching them, naming their commit, and applying Bench's fixes to them."""

import subprocess
from collections.abc import Iterable
from contextlib import ExitStack, contextmanager
from fnmatch import fnmatchcase
from pathlib import Path

from bench.locks import BusyError, shared
from bench.suites.base import Fix, Pin
from bench.suites.suite import Checkout, Task

GIT_SECONDS = 60


def fetch(pin: Pin, target: Path):
    """Check out `pin` in the folder `target`, downloading only that commit."""
    git = ["git", "-C", str(target)]
    if not target.exists():
        target.mkdir(parents=True)
        _ = subprocess.run([*git, "init", "-q"], check=True, text=True)
        _ = subprocess.run([*git, "remote", "add", "origin", pin.url], check=True, text=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, check=False, text=True)
    if head.stdout.strip() != pin.commit:
        _ = subprocess.run([*git, "fetch", "-q", "--depth", "1", "origin", pin.commit], check=True, text=True)
        # The fixes to the old commit's files would stop the checkout.
        _ = subprocess.run([*git, "checkout", "-q", "-f", "--detach", pin.commit], check=True, text=True)


def checkout_revision(root: Path):
    # Git would otherwise walk up to the Bench repository.
    if not (root / ".git").exists():
        return None
    try:
        head = subprocess.run(
            ["git", "--git-dir=.git", "rev-parse", "--verify", "HEAD^{commit}"],
            cwd=root,
            capture_output=True,
            check=True,
            text=True,
            timeout=5,
        )
    except OSError, subprocess.SubprocessError:
        return None
    return head.stdout.strip() or None


def run_git(root: Path, *args: str):
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        timeout=GIT_SECONDS,
        capture_output=True,
        encoding="utf-8",
        check=False,
        start_new_session=True,
    )
    if result.returncode:
        message = f"git {args[0]} failed with exit code {result.returncode}"
        raise RuntimeError(message)
    return result.stdout


def fixed(name: str, text: str, fixes: Iterable[Fix]):
    for fix in fixes:
        if fnmatchcase(name, fix.files):
            text = fix.apply(text)
    return text


def fixable(folder: Path, fixes: Iterable[Fix]):
    """The files the fixes are for. Applying them to other files could fail on binary content."""
    return {path for fix in fixes for path in folder.rglob(fix.files) if path.is_file(follow_symlinks=False)}


def changes(root: Path, folders: Iterable[Path], fixes: tuple[Fix, ...]):
    """Tracked files in the tasks' folders that differ from the pinned commit with the fixes applied."""
    folders = sorted(set(folders))
    paths = [str(folder.relative_to(root)) for folder in folders]
    # -z leaves unusual names unquoted. A rename would add a second name, so none is looked for.
    options = ("--porcelain", "--no-renames", "--untracked-files=no", "-z")
    rows = run_git(root, "status", *options, "--", *paths).split("\0")
    edited = {root / row[3:]: row[:2] for row in rows if row}
    found = {path for path, state in edited.items() if state != " M"}
    candidates = {path for folder in folders for path in fixable(folder, fixes)} - found
    found |= edited.keys() - candidates
    for path in candidates:
        text = path.read_text(encoding="utf-8")
        committed = run_git(root, "show", f"HEAD:{path.relative_to(root)}") if path in edited else text
        if fixed(path.name, committed, fixes) != text:
            found.add(path)
    return tuple(sorted(found))


def restore(root: Path, folders: Iterable[Path], fixes: tuple[Fix, ...]):
    """Bring the tasks' folders to the pinned commit with the fixes applied. Deletes every other change
    there."""
    folders = sorted(set(folders))
    paths = [str(folder.relative_to(root)) for folder in folders]
    _ = run_git(root, "checkout", "HEAD", "--", *paths)
    _ = run_git(root, "clean", "-ffdxq", "--", *paths)
    for path in {path for folder in folders for path in fixable(folder, fixes)}:
        text = path.read_text(encoding="utf-8")
        if (repaired := fixed(path.name, text, fixes)) != text:
            _ = path.write_text(repaired, encoding="utf-8")


def checkout_lock(suite: str):
    return f"bench-{suite}-checkout"


class CheckoutError(RuntimeError):
    """A suite's files are not as `bench fetch` leaves them, or a fetch is changing them."""


@contextmanager
def ready_checkouts(tasks: Iterable[Task]):
    """Check the files the tasks share, and keep `bench fetch` from changing them meanwhile."""
    folders: dict[str, set[Path]] = {}
    suites: dict[str, tuple[Checkout, Path]] = {}
    for task in tasks:
        if isinstance(task.suite.source, Checkout):
            suites[task.suite.name] = task.suite.source, task.root
            folders.setdefault(task.suite.name, set()).add(task.folder)
    with ExitStack() as held:
        for name, (source, root) in suites.items():
            try:
                held.enter_context(shared(checkout_lock(name)))
            except BusyError:
                message = f"`bench fetch {name}` is running"
                raise CheckoutError(message) from None
            if changes(root, folders[name], source.fixes):
                message = f"the {name} checkout is not ready. Run `bench fetch {name}`"
                raise CheckoutError(message)
        yield
