"""A built-in task that checks the harness handoff without any services."""

from pathlib import Path
from typing import override

from bench.reports import REPORT, Presence, UnsafeReport, matches, open_report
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
        try:
            with open_report(run_dir / "out") as report:
                if matches(report, "42", last_line=False):
                    return Grade(Status.PASS, "product matches", Presence.PRESENT)
        except FileNotFoundError, UnsafeReport:
            return Grade(Status.FAIL, f"no /out/{REPORT}", Presence.ABSENT)
        except UnicodeDecodeError:
            return Grade(Status.FAIL, f"{REPORT} is not valid UTF-8", Presence.PRESENT)
        return Grade(Status.FAIL, "wrong product", Presence.PRESENT)
