"""Says what the interpreter holds, for the moments when the model's context does not show it."""

import ast
import inspect
from collections.abc import Sized
from inspect import Parameter
from types import ModuleType
from typing import cast, final

from mcnulty.kernel.labels import cut, newest

CONTAINERS = (list, tuple, dict, set, frozenset)
FUNCTION_CHARACTERS = 1600
VARIABLE_CHARACTERS = 1600
IMPORT_CHARACTERS = 600
"""Per list, about 4 KB together. The oldest names give way first."""
SCOPES = (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
"""Expressions whose names are their own."""


def held(namespace: dict[str, object]):
    """The names the model's code bound, oldest first."""
    # Model code can bind keys that are not strings, such as globals()[1].
    items = list(cast("dict[object, object]", namespace).items())
    return {name: value for name, value in items if isinstance(name, str) and not name.startswith("_")}


def fingerprint(value: object):
    """Changes when a name is bound again or its container grows. Holds no reference, so what a call deletes
    is freed at once. A new value can land at the address of a deleted one and look the same."""
    address, kind, size = id(value), type(value).__name__, -1
    if isinstance(value, CONTAINERS):
        try:
            size = len(cast("Sized", value))
        except Exception:  # A model's own container may fail to count.
            size = -1
    return address, kind, size


def assigned(tree: ast.Module):
    """The names that the code's own top level assigns."""
    names: set[str] = set()
    waiting: list[ast.AST] = [*tree.body]
    while waiting:
        node = waiting.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
            continue
        if isinstance(node, SCOPES):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        waiting.extend(ast.iter_child_nodes(node))
    return names


def is_import(value: object):
    """Whether importing it again would bring it back: a module, or a function or class from one."""
    if isinstance(value, ModuleType):
        return True
    return (inspect.isclass(value) or inspect.isroutine(value)) and value.__module__ != "__main__"


def is_function(value: object):
    return inspect.isclass(value) or inspect.isfunction(value)


def argument(parameter: Parameter):
    stars = {Parameter.VAR_POSITIONAL: "*", Parameter.VAR_KEYWORD: "**"}.get(parameter.kind, "")
    default = cast("object", parameter.default)
    return f"{stars}{parameter.name}" + ("" if default is Parameter.empty else "=…")


def label(name: str, value: object, call: int | None = None):
    """A name with a function's arguments, or a variable's type and size and the call that set it."""
    if inspect.isclass(value):
        return f"{name} (class)"
    if inspect.isfunction(value):
        return f"{name}({', '.join(map(argument, inspect.signature(value).parameters.values()))})"
    kind = cut(type(value).__name__)
    size = f" of {len(cast('Sized', value))}" if isinstance(value, CONTAINERS) else ""
    return f"{name} ({kind}{size}{f', call {call}' if call else ''})"


def listed(title: str, labels: list[str], characters: int):
    return [f"{title}: {', '.join(newest(labels, characters))}"] if labels else []


@final
class Names:
    """Follows the interpreter's names from call to call."""

    def __init__(self):
        self.before: dict[str, tuple[int, str, int]] = {}
        self.calls: dict[str, int] = {}
        """The call that last set each name."""

    def begin(self, namespace: dict[str, object]):
        self.before = {name: fingerprint(value) for name, value in held(namespace).items()}

    def end(self, namespace: dict[str, object], number: int, tree: ast.Module | None):
        """The names that call `number` set. `tree` is the code of a call that ran to its end, whose
        assignments all count."""
        now = held(namespace)
        sure = assigned(tree) if tree else set[str]()
        changed = [
            name for name, value in now.items() if name in sure or self.before.get(name) != fingerprint(value)
        ]
        self.calls = {name: call for name, call in self.calls.items() if name in now}
        self.calls.update(dict.fromkeys(changed, number))
        return changed

    def saved(self, namespace: dict[str, object], names: list[str]):
        """What a call that stopped early left behind, without imports."""
        functions, variables, _ = self.labels({name: namespace[name] for name in names if name in namespace})
        return ", ".join(newest([*functions, *variables]))

    def inventory(self, namespace: dict[str, object]):
        """All names. Functions come first, because the model can use them again."""
        functions, variables, imports = self.labels(held(namespace), calls=True)
        parts = [
            *listed("functions", functions, FUNCTION_CHARACTERS),
            *listed("variables", variables, VARIABLE_CHARACTERS),
            *listed("imports", imports, IMPORT_CHARACTERS),
        ]
        return "; ".join(parts)

    def labels(self, values: dict[str, object], *, calls: bool = False):
        functions: list[str] = []
        variables: list[str] = []
        imports: list[str] = []
        for name, value in values.items():
            try:
                if is_import(value):
                    imports.append(name)
                    continue
                text = label(name, value, self.calls.get(name) if calls else None)
                (functions if is_function(value) else variables).append(text)
            except Exception:  # A model's object may fail any check.
                variables.append(name)
        return functions, variables, imports
