import subprocess
from dataclasses import replace
from pathlib import Path

from bench.revisions import read_code, save_patch


def git(root: Path, *args: str):
    author = ["-c", "user.name=a", "-c", "user.email=a@example.com", "-c", "commit.gpgsign=false"]
    result = subprocess.run(["git", *author, *args], cwd=root, check=True, text=True, capture_output=True)
    return result.stdout


def test_the_recorded_code_can_be_rebuilt(tmp_path: Path):
    package, pricing, dockerfile = (tmp_path / name for name in ("bench", "providers", "proxy.Dockerfile"))

    def read():
        return read_code(tmp_path, package, dockerfile, pricing, ())

    def after(path: Path, text: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(text, encoding="utf-8")
        return read()

    for path in (package / "grade.py", pricing / "provider.py", dockerfile, tmp_path / "README.md"):
        path.parent.mkdir(exist_ok=True)
        path.touch()
    unversioned = read()
    assert (unversioned.version.commit, unversioned.patch) == (None, "")
    assert unversioned.version.flag_check
    _ = git(tmp_path, "init", "-q")
    _ = git(tmp_path, "add", ".")
    _ = git(tmp_path, "commit", "-qm", "first")
    # A user's own settings and an editor's hidden files must not change what is recorded.
    for setting in ("diff.noprefix=true", "color.ui=always", "diff.external=false", "diff.context=0"):
        _ = git(tmp_path, "config", *setting.split("="))
    _ = after(package / ".grade.py.swp", "unsaved")
    _ = after(package / ".idea/inspections/profile.xml", "settings")
    first = after(tmp_path / "README.md", "words")
    assert first.version == replace(unversioned.version, commit=git(tmp_path, "rev-parse", "HEAD").strip())

    digests = {first.version.digest}
    for path in (
        package / "grade.py",
        package / "new.py",
        pricing / "provider.py",
        pricing / "access.py",
        dockerfile,
    ):
        digests.add(after(path, "changed").version.digest)
    assert len(digests) == 6
    # Neither can change a run or its price.
    digest = read().version.digest
    assert after(package / "dashboard/api.py", "pass").version.digest == digest
    assert after(pricing / "client.py", "pass").version.digest == digest
    assert "new.py" in git(tmp_path, "status", "--porcelain", "--untracked-files=all"), (
        "the index is untouched"
    )

    _ = (package / "lines.py").write_bytes(b"one\r\ntwo\rthree\n")
    clone = tmp_path.with_name(f"{tmp_path.name}-clone")
    _ = git(tmp_path, "clone", "-q", ".", str(clone))
    code = read()
    save_patch(tmp_path, code)
    _ = git(clone, "apply", str(tmp_path / code.version.patch_name))
    assert (clone / "bench/lines.py").read_bytes() == b"one\r\ntwo\rthree\n"
    for name in ("bench/grade.py", "bench/new.py", "providers/provider.py", "proxy.Dockerfile"):
        assert (clone / name).read_text(encoding="utf-8") == "changed"
