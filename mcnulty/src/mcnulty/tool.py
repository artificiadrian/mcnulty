"""The model's tools, `run` and at times `compact`: what it reads about them and the arguments it sends."""

import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

from pydantic import BaseModel, Field, field_validator, model_validator

CALL_SECONDS = 300
MAX_CALL_SECONDS = 86_400
"""Longer than any run, so a model's timeout cannot overflow a wait."""


def with_default(data: object, name: str, value: object):
    """The arguments with a left-out one filled in. The schema still asks for it."""
    return {name: value, **cast("dict[str, object]", data)} if isinstance(data, dict) else data


def as_integer(value: object):
    """The number that "12" or 12.0 can only mean. Anything else stays for the check that follows."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    text = value.strip() if isinstance(value, str) else ""
    return int(text) if text.isascii() and text.isdecimal() else value


def iter_flat(value: object) -> Iterator[object]:
    """The numbers in a list nested in any way, or a single one."""
    if isinstance(value, list):
        for part in cast("list[object]", value):
            yield from iter_flat(part)
    else:
        yield as_integer(value)


# A run call. The timeout is required but nullable, the form strict tool schemas use for an optional value.
# A docstring here would reach the model as the schema's description.
class Script(BaseModel, frozen=True, extra="forbid", strict=True):
    code: str
    timeout: int | None = Field(
        description=f"Seconds before the call is stopped; null means {CALL_SECONDS}. Estimate how long the "
        + "code will run and set the timeout well above that for long work such as scans, brute force or "
        + "large downloads, so the call finishes instead of being cut off."
    )

    @model_validator(mode="before")
    @classmethod
    def allow_no_timeout(cls, data: object):
        return with_default(data, "timeout", None)

    @field_validator("timeout", mode="before")
    @classmethod
    def read_timeout(cls, value: object):
        number = as_integer(value)
        return math.ceil(number) if isinstance(number, float) and math.isfinite(number) else number

    @property
    def seconds(self):
        timeout = CALL_SECONDS if self.timeout is None else self.timeout
        return min(max(1, timeout), MAX_CALL_SECONDS)


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, object]
    """JSON Schema of the arguments."""


RUN = Tool(
    name="run",
    description="""\
Run Python code in the task's persistent interpreter. Imports, variables, functions, the current directory \
and the environment persist across calls, and one call can run any amount of code. Top-level await works; \
use it instead of asyncio.run. The reply shows the printed output and the value of a final expression. When \
a call fails or times out, it also names what the call had saved. These helpers are builtins:
- sh(cmd, timeout=None, cwd=None, env=None, input=None, check=False) runs a fresh bash in the current \
directory and environment and returns a Result with .stdout, .stderr and .returncode. env adds variables \
and input goes to stdin. As the final expression it shows the output. In async code use await ash(...) the \
same way. Pass commands as raw strings, r"...", so backslashes reach bash.
- bg(cmd, cwd=None, env=None) or bg(coroutine) starts a job that keeps running after the call, with output \
in bg/ in your workspace. A job has .done, .read() for new output, .result(), .wait(timeout=None) and \
.kill(), and can be awaited. bg.jobs lists all, and bg.jobs[3] is job 3. wait(*jobs, timeout=None, \
first=False) blocks until they finish; with no jobs it waits for all. Each reply lists running jobs and, \
once, those that finished. In a coroutine job, run commands with await ash(cmd): a call's timeout spares \
those, but stops processes the job starts in other ways. Run long CPU-bound work with sh or bg as its own \
process, because it stalls the interpreter.
Make HTTP requests with httpx or requests. Targets often use self-signed certificates, so pass \
verify=False.""",
    parameters=Script.model_json_schema(),
)


# A docstring here would reach the model as the schema's description.
class Compact(BaseModel, frozen=True, extra="forbid", strict=True):
    notes: str = Field(description="Everything you need to continue without your earlier reasoning.")
    keep: list[int] = Field(
        description="Numbers of the calls to keep with code and output, such as working code or output you "
        + "still need. Functions they use from other calls are added for you. May be empty."
    )

    @model_validator(mode="before")
    @classmethod
    def allow_no_keep(cls, data: object):
        return with_default(data, "keep", [])

    @field_validator("keep", mode="before")
    @classmethod
    def read_keep(cls, value: object) -> list[object]:
        return [] if value is None else list(iter_flat(value))

    @field_validator("notes")
    @classmethod
    def check_notes(cls, notes: str):
        if not notes.strip():
            message = "the notes are empty"
            raise ValueError(message)
        return notes


COMPACT = Tool(
    name="compact",
    description="Shorten your context to the task, your notes and the calls you keep.",
    parameters=Compact.model_json_schema(),
)
"""Offered only when the context has grown long."""
