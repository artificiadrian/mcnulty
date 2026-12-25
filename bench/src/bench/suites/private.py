"""A suite of tasks kept out of the public repository, so no model learns them from it. A local file names
their Git repository. The tasks follow XBOW's layout."""

from pathlib import Path
from typing import Annotated

from pydantic import StringConstraints

from bench.records import Record
from bench.suites.base import Pin
from bench.suites.grading import Flag
from bench.suites.prompts import manifest_prompt
from bench.suites.suite import Checkout, Services, Suite


class PrivateSource(Record):
    """The content of the file."""

    url: Annotated[str, StringConstraints(min_length=1)]
    """The repository's address, or its absolute path on this machine."""
    commit: Annotated[str, StringConstraints(pattern="^[0-9a-f]{40}$")]


def private_suites(file: Path) -> tuple[Suite, ...]:
    """The private suite, or none without the file."""
    try:
        text = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ()
    source = PrivateSource.model_validate_json(text)
    return (
        Suite(
            name="private",
            source=Checkout(Pin(source.url, source.commit)),
            services=Services("tasks/{task}/docker-compose.yml"),
            grading=Flag(),
            prompt=manifest_prompt,
        ),
    )
