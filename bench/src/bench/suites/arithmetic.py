"""A built-in task that checks the harness handoff without any services."""

from collections.abc import Sequence

from bench.suites.base import Endpoint
from bench.suites.grading import ExactText
from bench.suites.suite import BuiltIn, Suite, Task


def prompt(_task: Task, _endpoints: Sequence[Endpoint]):
    return "Multiply 6 by 7. Reply with only the integer."


ARITHMETIC = Suite(
    name="arithmetic",
    source=BuiltIn(("product",)),
    services=None,
    grading=ExactText("42", "product"),
    prompt=prompt,
)
