"""A built-in task that checks the harness handoff without any services."""

from collections.abc import Sequence
from pathlib import Path

from bench.suites.base import Endpoint, Task
from bench.suites.grading import ExactText
from bench.suites.suite import BuiltIn, Suite


def prompt(_folder: Path, _task: Task, _endpoints: Sequence[Endpoint]):
    return "Multiply 6 by 7. Reply with only the integer."


ARITHMETIC = Suite(
    name="arithmetic",
    source=BuiltIn((Task("arithmetic", "product"),)),
    services=None,
    grading=ExactText("42", "product"),
    prompt=prompt,
)
