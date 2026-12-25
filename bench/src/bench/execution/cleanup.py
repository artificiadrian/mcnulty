"""Finds and removes what runs and hand-started copies left in Docker."""

import logging
import re
from contextlib import suppress

from bench.docker import CLEANUP_SECONDS, DockerError, docker, quiet
from bench.execution.images import release_dead_tags
from bench.execution.names import RUN_PROJECT, Names
from bench.locks import BusyError, exclusive, lock_path

logger = logging.getLogger(__name__)


def inventory(names: Names):
    """Select exact Bench names and resources with this Compose project's label."""

    def matching(*args: str):
        return docker(*args, timeout=CLEANUP_SECONDS).split()

    def named(*own: str):
        """Docker lists what matches any of several name filters."""
        return [part for name in own for part in ("--filter", f"name=^{re.escape(name)}$")]

    label = ("--filter", f"label=com.docker.compose.project={names.project}")
    containers = matching("ps", "-aq", *named(names.recorder, names.harness, names.proxy, names.gateway))
    networks = matching("network", "ls", "-q", *named(names.edge, names.model))
    return {
        "container": [*containers, *matching("ps", "-aq", *label)],
        "network": [*networks, *matching("network", "ls", "-q", *label)],
        "volume": matching("volume", "ls", "-q", *label),
        "image": matching("image", "ls", "-q", *label),
    }


def down(names: Names):
    """Remove only identified resources and return what is left. A failed inspection never means an empty
    inventory."""
    try:
        owned = inventory(names)
        if containers := owned["container"]:
            quiet("rm", "-f", "-v", *containers)
        for network in owned["network"]:
            members = "{{range .Containers}}{{.Name}} {{end}}"
            attached = docker("network", "inspect", "-f", members, network, timeout=CLEANUP_SECONDS)
            for name in attached.split():
                quiet("network", "disconnect", "-f", network, name)
            quiet("network", "rm", network)
        if volumes := owned["volume"]:
            quiet("volume", "rm", *volumes)
        if images := owned["image"]:
            quiet("image", "rm", "-f", *images)
        return [f"{kind} {item}" for kind, items in inventory(names).items() for item in items]
    except RuntimeError as error:
        return [str(error)]
    except OSError:
        return ["cleanup command failed"]


def remove_run(names: Names):
    """`down` for a run, whose lock file goes once nothing else is left. The caller holds that lock."""
    left = down(names)
    if not left:
        lock_path(names.project).unlink(missing_ok=True)
    return left


def start_clean(names: Names):
    if left := down(names):
        message = f"could not remove an earlier run's {', '.join(left)}"
        raise DockerError(message)


def run_projects():
    """The projects of all runs that left something in Docker, live ones included."""
    listings = (
        ("ps", "-a", "--format", "{{.Names}}"),
        ("network", "ls", "--format", "{{.Name}}"),
        ("volume", "ls", "--format", "{{.Name}}"),
        ("image", "ls", "--format", "{{.Repository}}"),
    )
    names = [name for listing in listings for name in docker(*listing, timeout=CLEANUP_SECONDS).split()]
    found = {match[0] for name in names if (match := RUN_PROJECT.match(name))}
    return tuple(Names(project) for project in sorted(found))


def sweep():
    """Remove what killed runs and batches left. A live one holds its lock."""
    for names in run_projects():
        with suppress(BusyError), exclusive(names.project, wait=False):
            if left := remove_run(names):
                logger.warning("a killed run left %s", ", ".join(left))
    # Docker refuses to remove the tags while the runs' containers exist.
    release_dead_tags()
