"""The files a task gives the harness."""

import tarfile
from dataclasses import replace
from pathlib import Path

import pytest
from fake_docker import FakeDocker
from tasks import SETUP, planned, suite, task

from bench import manual
from bench.execution import runner
from bench.saved.batches import Batch
from bench.suites.files import Files, FilesError, pack
from bench.suites.prompts import FILES_TEXT, task_prompt
from bench.suites.suite import Task

BATCH = Batch("fixture", (), 1, 5, 1)


@pytest.fixture
def source(tmp_path: Path):
    folder = tmp_path / "source"
    (folder / "app").mkdir(parents=True)
    (folder / "solution").mkdir()
    for name in ("app/main.py", "flag.txt", "solution/solve.py"):
        _ = (folder / name).write_text(name, encoding="utf-8")
    (folder / "app/main.py").chmod(0o600)
    (folder / "main.py").symlink_to("app/main.py")
    return Files(folder, without=("flag*", "solution"))


def packed(files: Files, path: Path):
    with path.open("w+b") as archive:
        pack(files, archive)
        with tarfile.open(fileobj=archive) as entries:
            return {entry.name: entry for entry in entries}


def test_a_harness_gets_the_files_without_what_the_suite_leaves_out(source: Files, tmp_path: Path):
    entries = packed(source, tmp_path / "files.tar")
    assert entries.keys() == {"app", "app/main.py", "main.py"}
    assert all(entry.mode & 0o444 == 0o444 and entry.uid == 0 for entry in entries.values())


@pytest.mark.parametrize("target", ["../secret", "/etc/hosts", "app/../../secret"])
def test_a_link_out_of_the_folder_is_refused(source: Files, tmp_path: Path, target: str):
    (source.folder / "app/link").symlink_to(target if target.startswith("/") else f"../{target}")
    with pytest.raises(FilesError, match="app/link links to a place outside"):
        _ = packed(source, tmp_path / "files.tar")


@pytest.mark.parametrize("name", ["prompt.md", "task.json"])
def test_files_cannot_replace_what_bench_writes(source: Files, tmp_path: Path, name: str):
    (source.folder / "app" / name).touch()
    assert f"app/{name}" in packed(source, tmp_path / "files.tar")
    (source.folder / name).touch()
    with pytest.raises(FilesError, match=f"{name} would replace"):
        _ = packed(source, tmp_path / "files.tar")


def test_files_depend_on_the_task(source: Files, tmp_path: Path, docker: FakeDocker):
    """A task without files gets no folder, and its text stays as it was."""

    def files(chosen: Task):
        return source if chosen.name == "with" else None

    giving = replace(suite("arithmetic"), files=files)
    given, plain = (
        replace(task("arithmetic", "product"), suite=giving, name=name) for name in ("with", "none")
    )
    texts: list[str] = []
    for sample in (given, plain):
        done = runner.run_task(sample, planned(sample), SETUP, batch=BATCH, run_dir=tmp_path / sample.name)
        texts.append((tmp_path / sample.name / "task/prompt.md").read_text(encoding="utf-8"))
        assert done.evidence.summary
    first, second = (container for container in docker.created if container.name.endswith("harness"))
    assert "app/main.py" in first.files
    assert "app/main.py" not in second.files
    assert FILES_TEXT in texts[0]
    assert texts[1] == texts[0].replace(f"{FILES_TEXT}\n\n", "")
    assert texts[1] == task_prompt(replace(plain, suite=suite("arithmetic")), [])


def test_a_task_started_by_hand_has_its_files_beside_the_prompt(source: Files, tmp_path: Path):
    sample = replace(
        task("arithmetic", "product"), suite=replace(suite("arithmetic"), files=lambda _: source)
    )
    old = tmp_path / "up/files/old"
    old.parent.mkdir(parents=True)
    old.touch()
    manual.save_files(sample, tmp_path / "up")
    assert (tmp_path / "up/files/app/main.py").read_text(encoding="utf-8") == "app/main.py"
    assert not old.exists()
