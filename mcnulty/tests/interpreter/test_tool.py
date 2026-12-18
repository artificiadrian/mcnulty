import subprocess
import sys
from typing import Literal

import pytest
from pydantic import BaseModel

from mcnulty.interpreter.tool import TOOL, Script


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


def test_provider_selection_leaves_the_interpreter_unloaded():
    code = """
import sys
from mcnulty.providers import resolve
resolve()
assert "mcnulty.interpreter.worker" not in sys.modules
assert "mcnulty.interpreter.kernel" not in sys.modules
"""
    _ = subprocess.run([sys.executable, "-I", "-c", code], check=True, text=True)
