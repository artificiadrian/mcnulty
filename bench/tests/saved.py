"""Results for tests, built from the fields of a `result.json`."""

from bench.contract import Answer
from bench.saved.attempts import (
    Completed,
    Evidence,
    Graded,
    Planned,
    Result,
    SavedAttempt,
    parse_result,
    save_result,
)
from bench.verdicts import Grade, Status

GRADED = (Status.PASS, Status.FAIL, Status.UNGRADED)


def fields(result: Result) -> dict[str, object]:
    return save_result(result).model_dump()


def saved(task: str, status: Status, attempt: int = 1, **given: object) -> Result:
    """An attempt whose harness exited with 0, unless `given` says otherwise."""
    submitted = given.get("submitted")
    values = {
        "task": task,
        "answer": Answer.FLAG,
        "has_grader": status is not Status.UNGRADED,
        "attempt": attempt,
        "status": status,
        "grade": status if status in GRADED else None,
        "answer_present": None if submitted is None else True,
        "seconds": 0 if status is Status.INCOMPLETE else 1,
        "exit_code": None if status is Status.INCOMPLETE or given.get("timed_out") else 0,
    }
    return parse_result(SavedAttempt.model_validate(values | given))


def changed(result: Result, **given: object) -> Result:
    return parse_result(SavedAttempt.model_validate(fields(result) | given))


def facts(result: Result | Grade):
    """The saved fields. A grade is shown as those of an attempt that earned it."""
    if isinstance(result, Grade):
        planned = Planned("s/a", Answer.FLAG, has_grader=True, attempt=1)
        result = Graded(planned, Evidence(reason=result.detail, seconds=0), Completed(), result.verdict)
    return save_result(result)


def results(task: str, *statuses: Status, has_grader: bool = True):
    """Attempts at one task, in order."""
    return [saved(task, status, n, has_grader=has_grader) for n, status in enumerate(statuses, start=1)]
