import subprocess
import sys
from io import StringIO
from pathlib import Path
from typing import Literal

import pytest
from pydantic import BaseModel, StrictBool

from mcnulty import trace
from mcnulty.interpreter.tool import TOOL, Execution, Script


class StrictSchema(BaseModel):
    required: list[str]
    properties: dict[str, object]
    additionalProperties: Literal[False]


def test_the_tool_schema_is_strict():
    """OpenAI's strict mode needs every property required and no others allowed."""
    schema = StrictSchema.model_validate(TOOL.parameters)
    assert schema.required == list(schema.properties)
    assert TOOL.parameters == Script.model_json_schema()


@pytest.mark.parametrize(("timeout", "seconds"), [(None, 300), (0, 300), (-10, 1), (100_000, 86_400)])
def test_call_duration(timeout: int | None, seconds: int):
    assert Script(code="", timeout=timeout).seconds == seconds


class RecordedResult(BaseModel):
    truncated: StrictBool


@pytest.mark.parametrize(
    ("execution", "message", "cut"),
    [
        (Execution("ok"), "ok", False),
        (Execution("interrupted", 1), "[exit 1]\ninterrupted", False),
        (Execution("abc", full=Path("full")), "abc\n[output truncated; full output is full]", True),
    ],
)
def test_result(execution: Execution, message: str, cut: bool):
    assert execution.message == message
    stream = StringIO()
    trace.result(stream, 1, "call", execution, 1.0)
    assert RecordedResult.model_validate_json(stream.getvalue()).truncated is cut


def test_provider_selection_leaves_the_interpreter_unloaded():
    code = """
import sys
from mcnulty.providers import resolve
resolve()
assert "mcnulty.interpreter.worker" not in sys.modules
assert "mcnulty.interpreter.kernel" not in sys.modules
"""
    _ = subprocess.run([sys.executable, "-I", "-c", code], check=True, text=True)
