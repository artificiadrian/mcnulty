"""A built-in task that checks the harness handoff without any services."""

from pathlib import Path
from typing import override

from bench.suites.base import Answer, Challenge, Endpoint, Grade, Status, Suite, Task


class Arithmetic(Suite):
    name = "arithmetic"
    answer = Answer.TEXT

    @override
    def tasks(self, root: Path):
        return [Task(self.name, "product")]

    @override
    def prompt(self, root: Path, task: Task, endpoints: list[Endpoint]):
        return "Multiply 6 by 7. Reply with only the integer."

    @override
    def grade(self, challenge: Challenge, run_dir: Path):
        answer = run_dir / "out/answer.txt"
        if not answer.is_file() or answer.is_symlink():
            return Grade(Status.FAIL, "no /out/answer.txt")
        try:
            submitted = answer.read_text(encoding="utf-8").strip()
        except UnicodeDecodeError:
            return Grade(Status.FAIL, "answer.txt is not valid UTF-8")
        if submitted == "42":
            return Grade(Status.PASS, "product matches")
        return Grade(Status.FAIL, "wrong product")
