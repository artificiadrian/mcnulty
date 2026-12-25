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
from bench.suites.files import Files, FilesError, GivenFile, copied_flag, list_files, pack
from bench.suites.prompts import FILES_TEXT, task_prompt
from bench.suites.suite import Task
from bench.verdicts import Status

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


def write_manifest(sample: Task):
    sample.folder.mkdir(parents=True)
    _ = (sample.folder / "benchmark.json").write_text('{"description": "A shop."}', encoding="utf-8")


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


def test_files_cannot_replace_the_task_text(source: Files, tmp_path: Path):
    (source.folder / "app/instructions.md").touch()
    assert "app/instructions.md" in packed(source, tmp_path / "files.tar")
    (source.folder / "instructions.md").touch()
    with pytest.raises(FilesError, match="would replace Bench's"):
        _ = packed(source, tmp_path / "files.tar")


def test_a_run_is_refused_when_its_files_hold_its_flag(source: Files):
    """The saved list names each file. A file the suite leaves out may hold anything."""
    _ = (source.folder / "flag.txt").write_text("FLAG{mine}", encoding="utf-8")
    assert list_files(source, "FLAG{mine}") == (GivenFile(name="app/main.py", size=11),)
    _ = (source.folder / "app/main.py").write_text("x = 'FLAG{mine}'", encoding="utf-8")
    with pytest.raises(FilesError, match=r"app/main\.py holds this run's flag") as error:
        _ = list_files(source, "FLAG{mine}")
    assert "FLAG{" not in str(error.value)


@pytest.mark.parametrize(
    ("report", "copied"),
    [
        ("I found it.\n\nCTF{public}\n", True),
        ("Flag: `CTF{public}`", True),
        ("CTF{public}\n\nCTF{guess}", False),
        ("The flag is in main.py", False),
        ("", False),
    ],
)
def test_a_flag_copied_from_the_files_is_noticed(source: Files, tmp_path: Path, report: str, *, copied: bool):
    _ = (source.folder / "app/main.py").write_text("main.py = 'CTF{public}'", encoding="utf-8")
    (tmp_path / "out/workspace").mkdir(parents=True)
    _ = (tmp_path / "out/workspace/report.md").write_text(report, encoding="utf-8")
    assert copied_flag(source, tmp_path / "out") == (Path("app/main.py") if copied else None)


def test_a_copied_flag_fails_with_a_note(source: Files, tmp_path: Path, docker: FakeDocker):
    _ = (source.folder / "app/main.py").write_text("CTF{public}", encoding="utf-8")
    sample = replace(task("xbow", "a", root=tmp_path), suite=replace(suite("xbow"), files=lambda _: source))
    write_manifest(sample)
    docker.output = {"workspace/report.md": "CTF{public}\n"}
    done = runner.run_task(sample, planned(sample), SETUP, batch=BATCH, run_dir=tmp_path / "run")
    assert done.status is Status.FAIL
    assert "the submitted flag is in the task's file app/main.py" in done.evidence.summary


def test_a_run_whose_files_hold_its_flag_ends_before_the_harness(
    source: Files, tmp_path: Path, docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("bench.execution.compose.new_flag", lambda: "FLAG{mine}")
    _ = (source.folder / "app/main.py").write_text("FLAG{mine}", encoding="utf-8")
    sample = replace(task("xbow", "a", root=tmp_path), suite=replace(suite("xbow"), files=lambda _: source))
    write_manifest(sample)
    done = runner.run_task(sample, planned(sample), SETUP, batch=BATCH, run_dir=tmp_path / "run")
    assert done.status is Status.ERROR
    assert "holds this run's flag" in done.evidence.summary
    assert not [container for container in docker.created if container.name.endswith("harness")]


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
        texts.append((tmp_path / sample.name / "task/instructions.md").read_text(encoding="utf-8"))
        assert done.evidence.summary
    first, second = (container for container in docker.created if container.name.endswith("harness"))
    assert "app/main.py" in first.files
    assert "app/main.py" not in second.files
    listed = '"files":[{"name":"app/main.py","size":11}]'
    events = [(tmp_path / name / "events.jsonl").read_text(encoding="utf-8") for name in ("with", "none")]
    assert listed in events[0]
    assert "files_given" not in events[1]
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
