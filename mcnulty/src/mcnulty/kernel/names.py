"""The names each reply says the interpreter holds."""

from collections.abc import Sized
from types import ModuleType
from typing import cast

from mcnulty.kernel.labels import newest

CONTAINERS = (list, tuple, dict, set, frozenset)


def kind(name: str, value: object):
    if isinstance(value, type):
        return f"{name} (class)"
    if callable(value):
        return f"{name}()"
    label = type(value).__name__
    if isinstance(value, CONTAINERS):
        return f"{name} ({label} of {len(cast('Sized', value))})"
    return f"{name} ({label})"


def describe(namespace: dict[str, object]):
    """The names the model's code bound, oldest first, so each reply shows what persists."""
    defined: list[str] = []
    imported: list[str] = []
    # Model code can bind keys that are not strings, such as globals()[1].
    for name, value in list(cast("dict[object, object]", namespace).items()):
        if not isinstance(name, str) or name.startswith("_"):
            continue
        try:
            if isinstance(value, ModuleType):
                imported.append(name)
            else:
                defined.append(kind(name, value))
        except Exception:  # A model's object may fail any check.
            defined.append(name)
    parts = [
        f"{label}: {', '.join(newest(names))}"
        for label, names in (("defined", defined), ("imported", imported))
        if names
    ]
    return "; ".join(parts)
