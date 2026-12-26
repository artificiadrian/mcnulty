"""What a harness image receives and leaves behind. `HARNESS.md` describes it for people who build one."""

from enum import StrEnum
from pathlib import Path

TASK_FOLDER = "/task"
INSTRUCTIONS = "instructions.md"
OUT_FOLDER = "/out"
REPORT = Path("workspace/report.md")
"""The final report, below the output folder."""
STOP_REASON = Path("stop_reason.txt")
CANCELLED_EXIT = 130
"""The exit code of a process stopped by Ctrl-C: 128 plus SIGINT."""


class Answer(StrEnum):
    """What the task asks the harness for."""

    TEXT = "text"
    FLAG = "flag"
    NONE = "none"


class StopReason(StrEnum):
    """Optional categories a harness can report independently of Bench's observations."""

    COMPLETED = "completed"
    TURN_LIMIT = "turn_limit"
    TIME_LIMIT = "time_limit"
    COST_LIMIT = "cost_limit"
    CONTEXT_LIMIT = "context_limit"
    INTERPRETER_LOST = "interpreter_lost"
    REFUSAL = "refusal"
    INCOMPLETE = "incomplete"
    MALFORMED = "malformed"
    CANCELLED = "cancelled"
    ERROR = "error"
