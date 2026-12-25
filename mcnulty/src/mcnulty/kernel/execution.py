"""Runs the code of one call and shows its value or error."""

import ast
import inspect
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


def evaluate(
    code: ast.Module | ast.Expression, namespace: dict[str, object], runtime: Runtime, call: CallState
):
    mode = "exec" if isinstance(code, ast.Module) else "eval"
    compiled = cast("CodeType", compile(code, "<call>", mode, flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT))
    value = cast("object", eval(compiled, namespace))  # noqa: S307 - the machine is the boundary.
    if compiled.co_flags & inspect.CO_COROUTINE:
        # Code with top-level await compiles to a coroutine, which runs on the loop.
        return runtime.run(cast("Coroutine[object, object, object]", value), call)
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


def hint(error: BaseException, code: str):
    """A note for mistakes that plain Python habits cause."""
    if isinstance(error, SyntaxError) and any(line.lstrip()[:1] in ("!", "%") for line in code.splitlines()):
        error.add_note('Shell and magic lines are not Python; use sh(r"…").')
    obj = getattr(error, "obj", None) if isinstance(error, AttributeError) else None
    if inspect.iscoroutine(obj):
        error.add_note("This is a coroutine that was never run: await it first.")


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
    last = tree.body[-1] if tree.body else None
    if isinstance(last, ast.Expr):
        _ = tree.body.pop()
    _ = evaluate(ast.Module(tree.body, type_ignores=[]), namespace, runtime, call)
    if isinstance(last, ast.Expr):
        value = evaluate(ast.Expression(last.value), namespace, runtime, call)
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
