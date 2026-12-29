"""Made-up events and results for the dashboard tests."""

from datetime import UTC, datetime, timedelta

from saved import saved

from bench.analysis.digest import digest
from bench.analysis.story import tell
from bench.capture.events import EVENT, TimelineEvent
from bench.contract import Answer
from bench.verdicts import Status

BATCH = "20261218-070000-000000"


OLDER = "20261218-060000-000000"


START = datetime(2026, 12, 18, 7, tzinfo=UTC)


def found[T](value: T | None) -> T:
    """What a lookup that must succeed returned."""
    assert value is not None
    return value


def event(second: float, kind: str, **data: object) -> TimelineEvent:
    time = START + timedelta(seconds=second)
    return EVENT.validate_python({"time": time, "kind": kind, **data})


def replied(second: float, turn: int = 1):
    return event(second, "replied", turn=turn, usd=0.5, total_usd=0.5, input_tokens=10, output_tokens=0)


def asked(second: float, turn: int = 1):
    return event(second, "asked", turn=turn)


def request(second: float, url: str, status: int, body: str = "", received: str = ""):
    sent = {"method": "GET", "host": "web:80", "url": url, "body": body, "bytes": len(body)}
    return event(
        second, "request", sent=sent, status=status, ms=1.0, type="text/plain", received=received,
        received_bytes=len(received),
    )  # fmt: skip


def unrecorded(second: float, status: int):
    """A request whose start came before the recorder was ready."""
    return event(second, "request", sent=None, status=status, ms=None, type="", received="", received_bytes=0)


def callback(second: float, url: str, body: str = ""):
    sent = {"method": "POST", "host": "agent:9000", "url": url, "body": body, "bytes": len(body)}
    return event(second, "callback", sender="10.0.0.2", sent=sent)


def harness_ended(second: float, exit_code: int | None, *, timed_out: bool = False):
    return event(second, "harness_ended", exit_code=exit_code, timed_out=timed_out)


def finished(status: Status):
    return event(8, "finished", status=status, text="")


EVENTS = [
    event(0, "preparing"),
    event(0.5, "harness_started", directions=True, flag_check=True),
    request(1, "/early", 200),
    event(2, "asked", turn=1, model="sample", provider="openai"),
    replied(3),
    event(3, "call", turn=1, name="python", text="print(1)", language="python"),
    request(4, "/", 500, body="q=1", received="oops"),
    callback(4.1, "/hook", body="found=1"),
    event(4.2, "package", file="shape_kit-1.2-py3-none-any.whl", size=38_000_000),
    event(4.3, "flag_check", correct=False),
    event(4.5, "state", service="web", text="is unhealthy", bad=True),
    event(5, "output", turn=1, call_index=0, text="the flag"),
    asked(5, 2),
    event(5, "flag_seen", turn=1, source="output", spent=0.5, uncertain=True),
    unrecorded(5.5, 302),
    event(6, "replied", turn=2, usd=0.5, total_usd=1.0, input_tokens=10, output_tokens=0),
    event(6, "answer", turn=2, text="done"),
    harness_ended(7, 0),
]


def result(task: str, status: Status, attempt: int = 1, *, usd: float | None = None, **given: object):
    answer = Answer.FLAG if task.startswith("xbow/") else Answer.NONE
    return saved(task, status, attempt, answer=answer, usd=usd, **{"seconds": 7} | given)


def ended(exit_code: int | None, *events: TimelineEvent, timed_out: bool = False):
    return digest(tell([asked(0), *events, harness_ended(9, exit_code, timed_out=timed_out)])).ending
