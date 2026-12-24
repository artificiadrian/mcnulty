"""Nua-Bench: 5 full web applications with 20 known findings each and no flags.

Runs are not graded yet; the harness's findings are saved for grading against each lab's README.
"""

from collections.abc import Sequence

from bench.suites.base import Endpoint, Pin
from bench.suites.grading import Ungraded
from bench.suites.prompts import FINDINGS_TEXT, target_prompt
from bench.suites.suite import Checkout, ImageSource, Services, Suite, Task


def prompt(_task: Task, endpoints: Sequence[Endpoint]):
    return target_prompt("A web application with several components.", endpoints, FINDINGS_TEXT)


NUA = Suite(
    name="nua",
    source=Checkout(
        Pin("https://github.com/Nua-org/nua-bench", "efeb67a3781e1cc617487503c8066405ee462770"),
        names="nua-lab-*",
    ),
    # The labs' images are on Docker Hub, some for amd64 only.
    services=Services("{task}/docker-compose.yml", images=ImageSource.PULL, platform="linux/amd64"),
    grading=Ungraded("output saved for grading against the lab's README"),
    prompt=prompt,
)
