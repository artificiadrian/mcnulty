"""The suites' git checkouts: fetching them, naming their commit and undoing what a run changed."""

import subprocess
from pathlib import Path

from bench.locks import exclusive
from bench.suites.base import Pin

RESET_SECONDS = 30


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
        _ = subprocess.run([*git, "checkout", "-q", "--detach", pin.commit], check=True, text=True)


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


def reset_folder(root: Path, folder: Path, suite: str):
    """Restore a task's folder from git, which deletes every uncommitted file there. Returns what is left."""

    def git(*args: str):
        result = subprocess.run(
            ["git", "-C", str(root), *args, "--", str(folder.relative_to(root))],
            timeout=RESET_SECONDS,
            capture_output=True,
            text=True,
            check=False,
            start_new_session=True,
        )
        if result.returncode:
            message = f"git {args[0]} failed with exit code {result.returncode}"
            raise RuntimeError(message)
        return result.stdout

    with exclusive(f"bench-{suite}-checkout", wait=True):
        _ = git("checkout")
        _ = git("clean", "-fdx")
        return git("status", "--porcelain", "--ignored")
