"""Runs the code of one call and shows its value or error."""

import ast
import inspect
import re
import shutil
import signal
import sys
from collections.abc import Coroutine
from contextlib import suppress
from types import CodeType
from typing import cast

from mcnulty.kernel.runtime import CallState, Runtime
from mcnulty.kernel.shell import Result
from mcnulty.kernel.streams import report
from mcnulty.kernel.tracebacks import format_error
from mcnulty.kernel.watchdog import CallTimeout

LOOP_CALLS = {"create_task", "ensure_future", "gather", "shield", "current_task", "get_running_loop"}
"""What asyncio offers only while its loop runs."""


def compiled(code: ast.Module | ast.Expression):
    mode = "exec" if isinstance(code, ast.Module) else "eval"
    return cast("CodeType", compile(code, "<call>", mode, flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT))


def awaits(part: CodeType):
    """Code with top-level await compiles to a coroutine, which runs on the loop."""
    return bool(part.co_flags & inspect.CO_COROUTINE)


def run_part(part: CodeType, namespace: dict[str, object]):
    return cast("object", eval(part, namespace))  # noqa: S307 - the machine is the boundary.


async def run_on_loop(parts: list[CodeType], namespace: dict[str, object]):
    value = None
    for part in parts:
        value = run_part(part, namespace)
        if awaits(part):
            value = await cast("Coroutine[object, object, object]", value)
    return value


def needs_loop(statement: ast.stmt):
    """Whether a line starts work on the running event loop. A definition does so only when it is called."""
    if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return False
    names = {getattr(node, "attr", getattr(node, "id", None)) for node in ast.walk(statement)}
    return bool(names & LOOP_CALLS)


def stages(tree: ast.Module):
    """The code in the pieces that run one after another, each on the loop if its last part awaits."""
    match tree.body:
        case [*before, ast.Expr(value=last)]:
            final = compiled(ast.Expression(last))
            # Only what a final await may need goes to the loop with it. The timeout cannot interrupt code
            # there, and libraries refuse to block it.
            loop_lines = (index for index, line in enumerate(before) if awaits(final) and needs_loop(line))
            start = next(loop_lines, len(before))
            first, rest = (compiled(ast.Module(part, [])) for part in (before[:start], before[start:]))
            return [first], [rest, final]
        case _:
            return ([compiled(tree)],)


def evaluate(tree: ast.Module, namespace: dict[str, object], runtime: Runtime, call: CallState):
    """Run the code and return the value of a final expression, or None."""
    value = None
    for parts in stages(tree):
        if awaits(parts[-1]):
            value = runtime.run(run_on_loop(parts, namespace), call)
        else:
            for part in parts:
                value = run_part(part, namespace)
    return value


def results(value: object) -> list[Result]:
    """The Results a final expression shows: itself, or those in a list or tuple it is."""
    items = cast("tuple[object, ...]", value) if isinstance(value, list | tuple) else (value,)
    return [item for item in items if isinstance(item, Result)]


def display(value: object, call: CallState):
    """Show a final expression's value. A Result shows its output; a coroutine gets a hint."""
    call.shown.extend(results(value))
    if isinstance(value, Result):
        text = value.display()
    elif inspect.iscoroutine(value):
        cast("Coroutine[object, object, object]", value).close()
        text = f"<coroutine {value.__qualname__}(), not started: await it, or pass it to bg()>"
    else:
        try:
            text = repr(value)
        except Exception as error:  # A model's repr may fail; the call must not.
            text = f"<repr failed: {type(error).__name__}: {error}>"
    if text:
        print(text)


SHELL_WORDS = {"cd", "export", "source", "set"}
"""Common commands that bash has built in, so they are not on PATH."""
SHELL_BLOCK = re.compile(r"(for|while|until|if)\b.*(;|\s)(do|then)\b")
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=\S*$")


def shell_like(code: str):
    """Whether code that failed looks like shell commands, judged by its first command."""
    lines = (line.strip() for line in code.splitlines())
    told = (line for line in lines if line and not line.startswith("#") and not ASSIGNMENT.match(line))
    first = next(told, "")
    if SHELL_BLOCK.match(first):
        return True
    word, *rest = first.split() or [""]
    # A Python name can be a command's name too, as in `file = open(`.
    python = bool(rest) and rest[0].startswith(("=", ":", ",", "+"))
    return not python and (word in SHELL_WORDS or shutil.which(word) is not None)


def hint(error: BaseException, code: str):
    """A note for mistakes that plain Python habits cause."""
    magic = any(line.lstrip()[:1] in ("!", "%") for line in code.splitlines())
    # `ls -la /tmp` is valid Python, a subtraction and a division, so it fails on the name.
    if (isinstance(error, SyntaxError) and magic) or (
        isinstance(error, SyntaxError | NameError) and shell_like(code)
    ):
        error.add_note('This runs as Python. Wrap a shell command in sh(r"…").')
    obj = getattr(error, "obj", None) if isinstance(error, AttributeError) else None
    if inspect.iscoroutine(obj):
        error.add_note("This is a coroutine that was never run: await it first.")
    if isinstance(error, TypeError) and "'bool' object is not callable" in str(error) and ".done()" in code:
        error.add_note("A job's done takes no parentheses: write job.done.")


def exit_status(error: SystemExit):
    code = cast("object", error.code)
    if code is None:
        return 0
    if isinstance(code, int):
        return code % 256
    try:
        report(f"{code}\n")
    except Exception:  # A model's object may fail to print.
        report("<exit message could not be printed>\n")
    return 1


def run_code(code: str, namespace: dict[str, object], runtime: Runtime, call: CallState):
    tree = ast.parse(code, "<call>")
    call.tree = tree
    value = evaluate(tree, namespace, runtime, call)
    if value is not None:
        namespace["_"] = value
        display(value, call)


def settle():
    """Undo what the code may have left behind: an alarm would interrupt the kernel itself, and a wrapper
    that a script put around sys.stdout may still hold text."""
    _ = signal.setitimer(signal.ITIMER_REAL, 0)
    for stream in (sys.stdout, sys.stderr):
        with suppress(Exception):
            _ = stream.flush()


def execute(code: str, namespace: dict[str, object], runtime: Runtime, call: CallState):
    status = 0
    try:
        try:
            run_code(code, namespace, runtime, call)
        finally:
            settle()
    except SystemExit as error:
        status = exit_status(error)
    except CallTimeout:
        raise
    except BaseException as error:
        try:
            hint(error, code)
            text = format_error(error)
        except Exception:
            # The model's own exception class can raise when it is read.
            text = f"{type(error).__name__}, whose traceback could not be shown\n"
        report(text)
        status = 1
    report(call.footer())
    return status
