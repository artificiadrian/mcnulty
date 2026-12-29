"""Help that starts with an example, and short messages about a mistyped command."""

import argparse
import os
import sys
from collections.abc import Iterable
from difflib import get_close_matches
from typing import NoReturn, final, override

from bench.terminal.output import RUNNER, Style, read_output


@final
class MistypedError(Exception):
    """The arguments cannot be read."""

    def __init__(self, problem: str, usage: str, more: str):
        super().__init__(problem)
        self.usage = usage
        """The shortest valid form."""
        self.more = more
        """The command that explains the rest."""


@final
class Parser(argparse.ArgumentParser):
    def __init__(
        self,
        *,
        example: str,
        shortest: str,
        others: str = "",
        prog: str | None = None,
        description: str | None = None,
        epilog: str | None = None,
        color: bool = True,
    ):
        """`shortest` is the shortest valid usage, and `others` what else can follow it."""
        super().__init__(
            prog=prog,
            usage=f"{shortest} {others}".rstrip(),
            description=description,
            epilog=epilog,
            color=color,
        )
        self.example = example
        self.shortest = shortest

    @override
    def format_help(self, formatter: argparse.HelpFormatter | None = None):
        out = read_output(sys.stdout, os.environ)
        heading, command = (
            out.paint("Example:", Style.BOLD),
            out.paint(f"{RUNNER} {self.example}", Style.CYAN),
        )
        return f"{heading}\n  {command}\n\n{super().format_help(formatter)}"

    @override
    def error(self, message: str) -> NoReturn:
        # The help lists the choices.
        problem = message.partition(" (choose from")[0]
        problem = problem.replace("the following arguments are required: ", "missing ")
        raise MistypedError(problem, f"{RUNNER} {self.shortest}", f"{RUNNER} {self.prog} --help")


def suggestion(typed: str, known: Iterable[str]):
    """Asks whether the user meant the most similar name. Empty when none is similar."""
    close = get_close_matches(typed, tuple(known), n=1)
    return f"Did you mean {close[0]}?" if close else ""
