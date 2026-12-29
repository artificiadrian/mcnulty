"""What a shortened conversation still shows of the run's calls."""

import ast
import dis
import warnings
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from types import CodeType
from typing import cast

RECENT = 5
"""The last calls stay whole, because the model is still working with them."""
NOTEBOOK_BYTES = 60 * 1024
"""About 20,000 tokens."""
CODE_BYTES = 8 * 1024
LINES = 100
"""Calls shown as one line. Older ones are only in their files."""
START_CHARACTERS = 80
NAMES = 5


@dataclass(frozen=True, slots=True)
class Cell:
    """One `run` call."""

    number: int
    code: str
    output: str
    """As the model saw it, without the status lines."""
    exit_code: int
    reasoning: str = ""
    """What the model thought and wrote before the call, as far as the provider returned it."""
    whole: bool = True
    """Whether the call's file holds all of its output."""
    lost: bool = False
    """Whether the interpreter was lost in this call, with all it held."""


@dataclass(frozen=True, slots=True)
class Definition:
    source: str
    uses: frozenset[str]


@dataclass(frozen=True, slots=True)
class Names:
    """How a call's code touches the interpreter's names."""

    uses: frozenset[str] = frozenset()
    definitions: frozendict[str, Definition] = frozendict()
    variables: frozenset[str] = frozenset()

    @property
    def bound(self):
        return self.definitions.keys() | self.variables


def iter_code(code: CodeType) -> Iterable[CodeType]:
    yield code
    for constant in cast("tuple[object, ...]", code.co_consts):
        if isinstance(constant, CodeType):
            yield from iter_code(constant)


def names_with(code: CodeType, *operations: str):
    return frozenset(
        cast("str", step.argval) for step in dis.get_instructions(code) if step.opname in operations
    )


def compiled(body: list[ast.stmt]):
    # Compiling, unlike a walk through the tree, tells a function's own names from the interpreter's.
    module = ast.Module(body, [])
    flags = ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
    return cast("CodeType", compile(module, "<call>", "exec", flags=flags, dont_inherit=True))


def used(code: CodeType):
    return frozenset(
        name for part in iter_code(code) for name in names_with(part, "LOAD_NAME", "LOAD_GLOBAL")
    )


def definition(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef, lines: Sequence[str]):
    first = min([node.lineno, *(part.lineno for part in node.decorator_list)])
    source = "\n".join(lines[first - 1 : node.end_lineno])
    return Definition(source, used(compiled([node])) - {node.name})


@cache
def names_in(code: str):
    """Empty for code that does not compile."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(code)
            whole = compiled(tree.body)
            # Python's own line breaks, which are fewer than those of `splitlines`.
            lines = code.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            definitions = {
                node.name: definition(node, lines)
                for node in tree.body
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            }
    except SyntaxError, ValueError, RecursionError, MemoryError:
        return Names()
    imported = {
        alias.asname or alias.name.partition(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    stored = names_with(whole, "STORE_NAME").union(
        *(names_with(part, "STORE_GLOBAL") for part in iter_code(whole))
    )
    variables = stored - definitions.keys() - imported
    # The type stub declares an `__init__` that takes no values.
    fixed = frozendict(definitions)  # pyright: ignore[reportCallIssue]
    return Names(used(whole), fixed, frozenset(variables))


def dependencies(cells: Sequence[Cell], shown: frozenset[int]):
    """What the shown calls use from the others: definitions as (name, call, source) and variables as
    (name, call)."""
    newest = {name: cell for cell in cells for name in names_in(cell.code).bound}
    definitions: list[tuple[str, int, str]] = []
    variables: list[tuple[str, int]] = []
    seen: set[str] = set()
    waiting = sorted({name for cell in cells if cell.number in shown for name in names_in(cell.code).uses})
    while waiting:
        name = waiting.pop()
        cell = newest.get(name)
        if name in seen or cell is None:
            continue
        seen.add(name)
        found = names_in(cell.code).definitions.get(name)
        if found:
            waiting.extend(sorted(found.uses))
        if cell.number in shown:
            continue
        if found:
            definitions.append((name, cell.number, found.source))
        else:
            variables.append((name, cell.number))
    return sorted(definitions, key=lambda item: item[1]), sorted(variables)


def clipped(text: str):
    data = text.encode("utf-8", "replace")
    if len(data) <= CODE_BYTES:
        return text
    return f"{data[:CODE_BYTES].decode('utf-8', 'ignore')}\n[… {len(data) - CODE_BYTES} bytes cut …]"


def whole(cell: Cell, mark: str):
    head = f"{mark} call {cell.number}, exit {cell.exit_code}"
    return f"{head}, code\n{clipped(cell.code)}\n{head}, output\n{cell.output}\n{mark} end"


def line(cell: Cell):
    names = sorted(names_in(cell.code).bound)
    more = ["…"] if len(names) > NAMES else []
    bound = f", set {', '.join([name[:START_CHARACTERS] for name in names[:NAMES]] + more)}" if names else ""
    # Only the start, because the code can be long.
    start = " ".join(cell.code[: 4 * START_CHARACTERS].split())
    text = start if len(start) <= START_CHARACTERS else f"{start[: START_CHARACTERS - 1]}…"
    return f"call {cell.number}, exit {cell.exit_code}{bound}: {text}"


def either(numbers: Iterable[int], word: str):
    *first, last = map(str, sorted(numbers))
    return f"{', '.join(first)} {word} {last}" if first else last


def render(cells: Sequence[Cell], shown: frozenset[int], keep: frozenset[int], mark: str):
    others = [cell for cell in cells if cell.number not in shown]
    definitions, variables = dependencies(cells, shown)
    known = {cell.number for cell in cells}
    parts: list[str] = []
    if unknown := keep - known:
        parts.append(f"There is no call {either(unknown, 'or')}.")
    if dropped := (keep & known) - shown:
        numbers = either(sorted(dropped)[-LINES:], "and")
        parts.append(f"These calls you kept did not fit here, so open their files: {numbers}.")
    if losses := [cell.number for cell in cells if cell.lost]:
        last = losses[-1]
        parts.append(
            f"The interpreter was lost in call {last}, so names and jobs from calls up to {last} are gone."
        )
    if hidden := others[:-LINES]:
        first, last = hidden[0].number, hidden[-1].number
        parts.append(f"Calls {first} to {last} are only in their files, unless they appear below.")
    if others:
        parts.append("\n".join(map(line, others[-LINES:])))
    if definitions:
        sources = (f"{mark} {name}, defined in call {n}\n{clipped(text)}" for name, n, text in definitions)
        parts.append("\n".join(("The calls below also use:", *sources, f"{mark} end")))
    if variables:
        parts.append("\n".join(f"{name}, last set in call {number}" for name, number in variables[:LINES]))
    parts.extend(whole(cell, mark) for cell in cells if cell.number in shown)
    return "\n\n".join(parts)


def notebook(cells: Sequence[Cell], keep: Iterable[int], mark: str):
    """The last calls and the kept ones with what they use from others, and one line for each other call.
    `mark` starts every line that is not a call's own text, so output cannot pretend to be one. Newer calls
    come first when not all fit."""
    kept = frozenset(keep)
    recent = [cell.number for cell in cells[-RECENT:]]
    older = [cell.number for cell in cells[:-RECENT] if cell.number in kept]
    shown: frozenset[int] = frozenset()
    text = render(cells, shown, kept, mark)
    for number in (*reversed(recent), *reversed(older)):
        longer = render(cells, shown | {number}, kept, mark)
        if len(longer.encode("utf-8", "replace")) <= NOTEBOOK_BYTES:
            shown, text = shown | {number}, longer
    return text
