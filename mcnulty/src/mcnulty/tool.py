"""The model's tools, `run` and at times `compact`: what it reads about them and the arguments it sends."""

from dataclasses import dataclass

from pydantic import BaseModel, Field, field_validator

CALL_SECONDS = 300
MAX_CALL_SECONDS = 86_400
"""Longer than any run, so a model's timeout cannot overflow a wait."""


# A run call. The timeout is required but nullable, the form strict tool schemas use for an optional value.
# A docstring here would reach the model as the schema's description.
class Script(BaseModel, frozen=True, extra="forbid", strict=True):
    code: str
    timeout: int | None = Field(
        description=f"Seconds before the call is stopped; null means {CALL_SECONDS}. Estimate how long the "
        + "code will run and set the timeout well above that for long work such as scans, brute force or "
        + "large downloads, so the call finishes instead of being cut off."
    )

    @property
    def seconds(self):
        return min(max(1, self.timeout or CALL_SECONDS), MAX_CALL_SECONDS)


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
use it instead of asyncio.run. The reply shows the printed output, the value of a final expression and the \
names you defined. These helpers are builtins:
- sh(cmd, timeout=None) runs a fresh bash in the current directory and environment and returns a Result \
with .stdout, .stderr and .returncode. As the final expression it shows the output. In async code use \
await ash(cmd, timeout=None). Pass commands as raw strings, r"...", so backslashes reach bash.
- bg(cmd) or bg(coroutine) starts a job that keeps running after the call, with output in bg/ in your \
workspace. A job has .done, .read() for new output, .result() and .cancel(), and can be awaited. \
wait(*jobs, timeout=None, first=False) blocks until they finish; with no jobs it waits for all. Each \
reply lists running jobs and, once, those that finished. In a coroutine job, run commands with \
await ash(cmd): a call's timeout spares those, but stops processes the job starts in other ways. Run \
long CPU-bound work with sh or bg as its own process, because it stalls the interpreter.
- as_json(), find_links() and find_forms() parse text, bytes, a Result or an HTTP response.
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
