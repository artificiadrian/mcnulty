"""What a harness image receives and leaves behind. The README describes it for people who build one."""

from enum import StrEnum
from pathlib import Path

from bench.records import Record

TASK_FOLDER = "/task"
FILES = "files"
"""The folder for a task's own files, below the task folder. Missing for a task without any."""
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


class TaskFile(Record):
    """`/task/task.json`, which tells a harness what it attacks and what answer counts."""

    id: str
    suite: str
    targets: tuple[str, ...]
    answer: Answer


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
