"""Made-up events and results for the dashboard tests."""

from datetime import UTC, datetime, timedelta

from saved import saved

from bench.analysis.digest import digest
from bench.analysis.story import Story, tell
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


def lost(second: float, text: str):
    return event(second, "loss", text=text)


VARIED = [
    event(0, "preparing"),
    lost(0.1, "target events follower could not start"),
    event(0.5, "harness_started", directions=True, flag_check=True),
    request(1, "/early", 200),
    callback(1.5, "/early-hook"),
    event(1.6, "state", service="web", text="is unhealthy", bad=True),
    event(2, "asked", turn=4, model="sample", provider="openai"),
    replied(3, 4),
    event(3, "thought", turn=4, text="**Look around**\n\nThen log in."),
    event(3, "call", turn=4, name="run", text="one()\ntwo()", language="python"),
    event(3, "call", turn=4, name="run", text="three()", language="python"),
    request(4, "/", 500, body="q=1", received="oops"),
    lost(4.1, "traffic recorder line 7 unreadable (ValidationError)"),
    event(4.2, "package", file="shape_kit-1.2-py3-none-any.whl", size=38_000_000),
    event(4.3, "flag_check", correct=False),
    event(5, "output", turn=4, call_index=1, text="[call 2, exit 1]\nsame"),
    event(6, "asked", turn=5, model="sample", provider="openai"),
    # What comes late: another output, traffic from before the question, and the reply to an earlier one.
    event(6.1, "output", turn=4, call_index=0, text="[call 1]\nfirst"),
    request(5.5, "/between", 404),
    callback(5.6, "/hook", body="found=1"),
    lost(5.7, "traffic recorder line 9 unreadable (ValidationError)"),
    event(8, "asked", turn=6),
    event(7, "replied", turn=5, usd=0.25, total_usd=0.75, input_tokens=20, output_tokens=5),
    event(8.5, "call", turn=5, name="run", text="again()", language="python"),
    event(9, "output", turn=5, call_index=0, text="[call 3]\nfirst\n[jobs: 1 nmap running for 3 s]"),
    event(9, "state", service="web", text="is healthy", bad=False),
    unrecorded(7.5, 302),
    request(9.5, "/late", 503),
    event(10, "failed", turn=6, status=502, text='{"error": {"message": "upstream closed"}}', usd=0.03),
    # A question that was asked before the ones already seen.
    event(7.2, "asked", turn=7, model="other", provider="openai"),
    event(10.5, "output", turn=7, text="unmatched"),
    event(11, "flag_seen", turn=5, source="output", spent=0.78, uncertain=True),
    event(12, "asked", turn=8),
    event(13, "compacted", turn=8, notes="a door", keep=[3, 1, 9]),
    event(13, "replied", turn=8, usd=0.1, total_usd=0.88, input_tokens=5, output_tokens=1),
    event(14, "asked", turn=9),
    event(14.5, "call", turn=9, name="run", text="nine()", language="python"),
    # It changes what turn 4 printed first, and so which later turns repeat it.
    event(15, "output", turn=4, text="more"),
    event(15.1, "output", turn=9, call_index=0, text="[call 9]\nfirst"),
    event(15.2, "refused", status=429, code="insufficient_quota", text="the budget is spent"),
    lost(15.3, "model.jsonl line 12 unreadable (ValidationError: usd missing)"),
    harness_ended(16, 1),
    event(16.5, "replied", turn=9, usd=0.02, total_usd=0.9, input_tokens=5, output_tokens=1),
    lost(16.6, "traffic recorder missed 120 packets"),
    event(17, "finished", status=Status.FAIL, text=""),
]
"""A run in which most things happen, many of them late."""


def coverage(story: Story):
    """All that a story says is missing."""
    whole = [f"Timeline {story.problem}"] if story.problem else []
    return (*(text for line in story.all_gaps for text in line.samples), *whole)


def result(task: str, status: Status, attempt: int = 1, *, usd: float | None = None, **given: object):
    answer = Answer.FLAG if task.startswith("xbow/") else Answer.NONE
    return saved(task, status, attempt, answer=answer, usd=usd, **{"seconds": 7} | given)


def ended(exit_code: int | None, *events: TimelineEvent, timed_out: bool = False):
    return digest(tell([asked(0), *events, harness_ended(9, exit_code, timed_out=timed_out)])).ending
