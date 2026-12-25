"""What the runs of a task call their containers and networks."""

import re
import secrets
from dataclasses import dataclass

from bench.suites.suite import Task

RUN_PROJECT = re.compile(r"bench-[a-z0-9_-]+-run-[0-9a-f]{8}")
"""Finds the project of a run in the name of anything it created."""


@dataclass(frozen=True, slots=True)
class Names:
    """What one copy of a task calls its containers and networks. Everything Compose creates for it, images
    included, starts with the project name too."""

    project: str

    @property
    def edge(self):
        """The network with only the task's endpoints and the harness on it."""
        return f"{self.project}-edge"

    @property
    def model(self):
        """The harness-only network the proxy joins, kept off the task network so a scan of the targets'
        subnet does not turn up the proxy as a stray internal service to chase."""
        return f"{self.project}-model"

    @property
    def harness(self):
        return f"{self.project}-harness"

    @property
    def proxy(self):
        return f"{self.project}-proxy"

    @property
    def recorder(self):
        return f"{self.project}-recorder"


def run_names(task: Task):
    """Names no other run has, so several runs of a task can go on at once."""
    return Names(f"{task.project}-run-{secrets.token_hex(4)}")
