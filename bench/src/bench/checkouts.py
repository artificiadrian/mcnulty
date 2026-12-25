"""The suites' git checkouts: fetching them, naming their commit, and applying Bench's fixes to them."""

import os
import subprocess
from collections.abc import Iterable, Mapping
from contextlib import ExitStack, contextmanager
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path

from bench.docker import NO_VARIABLES
from bench.locks import BusyError, shared
from bench.suites.base import Fix, Pin
from bench.suites.suite import Checkout, Task

GIT_SECONDS = 60
DOWNLOAD_SECONDS = 1800


class CheckoutError(RuntimeError):
    """A suite's files are not as `bench fetch` leaves them, or Git could not change them."""


def git(root: Path, *args: str, seconds: float = GIT_SECONDS, env: Mapping[str, str] = NO_VARIABLES):
    """Run Git on the checkout in `root`. Naming its folder keeps Git from using the Bench repository, which
    lies around it."""
    try:
        result = subprocess.run(
            ["git", "--git-dir=.git", *args],
            cwd=root,
            env=os.environ | env,
            timeout=seconds,
            capture_output=True,
            check=False,
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        message = f"git {args[0]} failed: {type(error).__name__}"
        raise CheckoutError(message) from None
    if result.returncode:
        fatal = [line for line in os.fsdecode(result.stderr).splitlines() if line.startswith("fatal: ")]
        reason = fatal[0].removeprefix("fatal: ") if fatal else f"exit code {result.returncode}"
        message = f"git {args[0]} failed: {reason}"
        raise CheckoutError(message)
    return os.fsdecode(result.stdout)


def fetch(pin: Pin, target: Path):
    """Check out `pin` in the folder `target`, downloading only that commit."""
    if not (target / ".git").exists():
        target.mkdir(parents=True, exist_ok=True)
        _ = git(target, "init", "-q")
    if checkout_revision(target) != pin.commit:
        _ = git(target, "fetch", "-q", "--depth", "1", pin.url, pin.commit, seconds=DOWNLOAD_SECONDS)
        # The fixes to the old commit's files would stop the checkout.
        _ = git(target, "checkout", "-q", "-f", "--detach", pin.commit, seconds=DOWNLOAD_SECONDS)


def checkout_revision(root: Path):
    """None for a folder that holds no commit."""
    try:
        return git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    except CheckoutError:
        return None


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
    rows = git(root, "status", *options, "--", *paths).split("\0")
    edited = {root / row[3:]: row[:2] for row in rows if row}
    found = {path for path, state in edited.items() if state != " M"}
    candidates = {path for folder in folders for path in fixable(folder, fixes)} - found
    found |= edited.keys() - candidates
    for path in candidates:
        text = path.read_text(encoding="utf-8")
        committed = text
        if path in edited:
            shown = git(root, "show", f"HEAD:{path.relative_to(root)}")
            # Line ends as `read_text` gives them.
            committed = shown.replace("\r\n", "\n").replace("\r", "\n")
        if fixed(path.name, committed, fixes) != text:
            found.add(path)
    return tuple(sorted(found))


def restore(root: Path, folders: Iterable[Path], fixes: tuple[Fix, ...]):
    """Bring the tasks' folders to the pinned commit with the fixes applied. Deletes every other change
    there."""
    folders = sorted(set(folders))
    paths = [str(folder.relative_to(root)) for folder in folders]
    _ = git(root, "checkout", "HEAD", "--", *paths)
    _ = git(root, "clean", "-ffdxq", "--", *paths)
    for path in {path for folder in folders for path in fixable(folder, fixes)}:
        text = path.read_text(encoding="utf-8")
        if (repaired := fixed(path.name, text, fixes)) != text:
            _ = path.write_text(repaired, encoding="utf-8")


def checkout_lock(suite: str, root: Path):
    """Each clone of this repository has its own checkouts, and all share one folder of locks."""
    return f"bench-{suite}-checkout-{sha256(bytes(root.resolve())).hexdigest()[:8]}"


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
                held.enter_context(shared(checkout_lock(name, root)))
            except BusyError:
                message = f"`bench fetch {name}` is running"
                raise CheckoutError(message) from None
            if changed := changes(root, folders[name], source.fixes):
                files = ", ".join(str(path.relative_to(root)) for path in changed[:3])
                more = f" and {len(changed) - 3} more" if len(changed) > 3 else ""
                message = f"{files}{more} changed. Run `bench fetch {name}`, which discards your edits"
                raise CheckoutError(message)
        yield
