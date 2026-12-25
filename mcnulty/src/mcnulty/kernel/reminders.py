"""Tells the model when it rebuilds something that exists."""

import ast
import builtins
import inspect
from contextlib import suppress
from dataclasses import dataclass
from types import CodeType
from typing import cast, final

from mcnulty.kernel.labels import newest

REMINDERS = 2
"""Per kind and task, so a model that prefers its own version is not nagged."""


def rebuildable(node: ast.stmt):
    """Whether the same source always gives the same function. A decorator or a computed default can make a
    repeated definition do something new."""
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) or node.decorator_list:
        return False
    defaults = (*node.args.defaults, *node.args.kw_defaults)
    return all(default is None or isinstance(default, ast.Constant) for default in defaults)


def functions(tree: ast.Module | None):
    """The source of each top-level function, without comments and layout."""
    found: dict[str, str] = {}
    for node in tree.body if tree else ():
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            _ = found.pop(node.name, None)
            # Code nested too deeply or with too long a number to print is only left out.
            with suppress(RecursionError, ValueError):
                if rebuildable(node):
                    found[node.name] = ast.unparse(node)
    return found


@dataclass(frozen=True, slots=True)
class Definition:
    source: str
    function: object


@final
class Reminders:
    """Notices a call that replaces a builtin helper or defines a function again that is still there."""

    def __init__(self, helpers: dict[str, object]):
        self.helpers = {
            name: " ".join((inspect.getdoc(helper) or "").split()).split(". ")[0].removesuffix(".")
            for name, helper in helpers.items()
            if callable(helper)
        }
        """What each helper does, from its docstring."""
        self.definitions: dict[str, Definition] = {}
        self.present: dict[str, str] = {}
        """Source of the functions that were still bound when the call started."""
        self.shadows: dict[str, object] = {}
        """The model's own values under helper names when the call started."""
        self.replaced = 0
        self.repeated = 0

    def begin(self, namespace: dict[str, object]):
        self.shadows = {name: namespace[name] for name in self.helpers if name in namespace}
        self.present = {
            name: definition.source
            for name, definition in self.definitions.items()
            if namespace.get(name) is definition.function
        }

    def end(self, namespace: dict[str, object], tree: ast.Module | None):
        """One line per kind of reminder the call earned. Reads what the call bound, so a call that failed
        or timed out counts up to that point."""
        replaced = [
            name
            for name in self.helpers
            if name in namespace
            and namespace[name] is not getattr(builtins, name, None)
            and (name not in self.shadows or namespace[name] is not self.shadows[name])
        ]
        repeated: list[str] = []
        for name, source in functions(tree).items():
            function = namespace.get(name)
            code = cast("object", getattr(function, "__code__", None))
            # The name may hold an earlier value when the call stopped before the definition.
            if name in self.helpers or not isinstance(code, CodeType) or code.co_filename != "<call>":
                continue
            earlier = self.definitions.get(name)
            if earlier is not None and earlier.function is function:
                continue
            if self.present.get(name) == source:
                repeated.append(name)
            self.definitions[name] = Definition(source, function)
        lines: list[str] = []
        if replaced and self.replaced < REMINDERS:
            self.replaced += 1
            described = "; ".join(f"{name}: {self.helpers[name]}" for name in replaced)
            lines.append(f"already a builtin helper, and del brings it back: {described}")
        if repeated and self.repeated < REMINDERS:
            self.repeated += 1
            names = ", ".join(newest(repeated))
            lines.append(f"still defined from an earlier call with the same code: {names}")
        return lines
