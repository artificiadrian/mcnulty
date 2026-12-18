from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

CALL_SECONDS = 300
# Longer than any run, so a model's timeout cannot overflow the kernel's alarm.
MAX_CALL_SECONDS = 86_400


class Script(BaseModel, frozen=True, extra="forbid", strict=True):
    code: str
    # Required but nullable, the form strict tool schemas use for an optional value. Tested.
    timeout: int | None = Field(
        description=f"Seconds before the call is stopped; null means {CALL_SECONDS}. Estimate how long the "
        + "code will run and set the timeout well above that for long work such as scans, brute force or "
        + "large downloads, so the call finishes instead of being cut off."
    )

    @property
    def seconds(self):
        return min(max(1, self.timeout or CALL_SECONDS), MAX_CALL_SECONDS)


@dataclass(frozen=True, slots=True)
class Execution:
    output: str
    exit_code: int = 0
    full: Path | None = None
    """The saved full output, named in the reply when it was cut. None when the output fit."""
    state: str = ""
    """The names the interpreter holds after the call, as the kernel lists them."""

    @property
    def truncated(self):
        return self.full is not None

    @property
    def message(self):
        prefix = f"[exit {self.exit_code}]\n" if self.exit_code else ""
        suffix = f"\n[output truncated; full output is {self.full}]" if self.truncated else ""
        state = f"\n[{self.state}]" if self.state else ""
        return prefix + self.output + suffix + state


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, object]
    """JSON Schema of the arguments."""


TOOL = Tool(
    "run_python",
    "Run Python code in the task's persistent interpreter and return its combined output.",
    Script.model_json_schema(),
)
