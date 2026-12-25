"""What the runs of a task call their containers and networks."""

import re
import secrets
from dataclasses import dataclass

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
        """The harness-only network that Bench's own servers join. A scan of the targets' subnet does not find
        them there, so the agent does not chase them as stray internal services."""
        return f"{self.project}-model"

    @property
    def harness(self):
        return f"{self.project}-harness"

    @property
    def proxy(self):
        return f"{self.project}-proxy"

    @property
    def gateway(self):
        return f"{self.project}-gateway"

    @property
    def recorder(self):
        return f"{self.project}-recorder"


def run_names(project: str):
    """Names no other run has, so several runs of a task can go on at once. RUN_PROJECT matches them."""
    return Names(f"{project}-run-{secrets.token_hex(4)}")
