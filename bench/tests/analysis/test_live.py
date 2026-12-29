"""Synthetic reads while a timeline is being written."""

from pathlib import Path

import pytest
from timelines import START, coverage, found, result

from bench.analysis import timelines
from bench.capture.events import Asked, Call, Language, Request
from bench.dashboard.library import Library
from bench.dashboard.turns import bodies, show_turn
from bench.locks import batch_lock, exclusive
from bench.saved.batches import save_summary, write_json
from bench.verdicts import Status


def line(event: Asked | Call | Request):
    return event.model_dump_json().encode() + b"\n"


def response(text: str):
    return line(
        Request(time=START, sent=None, status=200, ms=1, type="text/plain", received=text, received_bytes=4)
    )


def test_append_during_every_read_preserves_the_published_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    name = "20000102-030000-987124"
    batch = tmp_path / name
    path = batch / "drost/example/1/events.jsonl"
    path.parent.mkdir(parents=True)
    write_json(
        batch / "summary.json",
        [
            dict(
                task="drost/example",
                answer="flag",
                attempt=1,
                status="incomplete",
                grade=None,
                submitted=None,
                detail="",
                seconds=0,
                exit_code=None,
            )
        ],
    )
    _ = path.write_bytes(
        line(Asked(time=START, turn=1))
        + line(Call(time=START, turn=1, name="run", text="print('hi')", language=Language.PYTHON))
        + response("test") * 6
    )
    read = timelines.identity

    def append(path: Path):
        stamp = read(path)
        with path.open("ab") as file:
            _ = file.write(response(""))
        return stamp

    monkeypatch.setattr(timelines, "identity", append)
    library = Library(tmp_path)
    with exclusive(batch_lock(batch), wait=True):
        first = found(library.run(name, "drost/example", 1))
        facts = found(first.run.facts)
        assert (facts.problem, facts.gaps) == (None, 0)
        [row] = first.timeline
        turn = found(library.find_turn(name, "drost/example", 1, 1, row.revision))
        assert turn.revision == row.revision
        assert len(show_turn(turn, limit=5).requests) == 5
        assert len(show_turn(turn).requests) == row.statuses["2xx"] == 6
        preview = show_turn(turn).requests[0]
        assert preview.sent is None
        assert not preview.sent_preview
        assert preview.received_preview
        saved = bodies(turn, 0)
        assert saved
        assert saved.received == "test"
        second = found(library.run(name, "drost/example", 1))
        assert found(second.run.facts).requests > 6
        latest = found(library.find_turn(name, "drost/example", 1, 1, second.timeline[0].revision))
        assert latest.revision != row.revision
        assert latest.requests[0] is turn.requests[0]
        assert show_turn(latest).requests[0].received_preview == preview.received_preview
        assert not show_turn(latest).requests[-1].received_preview

        _ = path.write_bytes(line(Asked(time=START, turn=1)) + response("edit"))
        replaced = found(library.find_turn(name, "drost/example", 1, 1, row.revision))
        assert replaced.revision != row.revision
        assert show_turn(replaced).requests[0].received_preview != preview.received_preview


def test_only_complete_lines_are_reused(tmp_path: Path):
    path = tmp_path / "events.jsonl"
    first = line(Asked(time=START, turn=1))
    next_line = line(Asked(time=START, turn=2))
    _ = path.write_bytes(first + next_line[:-2])
    before = timelines.read_live(path, None, None)
    assert len(before.reading.story.turns) == 1
    assert timelines.read_live(path, before, None) is before
    with path.open("ab") as file:
        _ = file.write(next_line[-2:] + b"broken\n")
    after = timelines.read_live(path, before, None)
    assert after.rows[0] is before.rows[0]
    assert len(after.reading.story.turns) == 2
    assert coverage(after.reading.story) == ("Invalid events.jsonl line 3",)
    _ = path.write_bytes(first)
    short = timelines.read_live(path, after, None)
    assert len(short.reading.story.turns) == 1
    _ = path.write_bytes(next_line * 2)
    rewritten = timelines.read_live(path, short, None)
    assert rewritten.rows[0] == Asked.model_validate_json(next_line)
    other = tmp_path / "replacement"
    _ = other.write_bytes(first)
    _ = other.replace(path)
    assert timelines.read_live(path, rewritten, None).rows == before.rows


def test_live_read_failure_is_not_a_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "events.jsonl"
    _ = path.write_bytes(line(Asked(time=START, turn=1)))

    def interrupted(*_args: object, **_kwargs: object):
        raise PermissionError

    monkeypatch.setattr(Path, "open", interrupted)
    with pytest.raises(PermissionError):
        _ = timelines.read_live(path, None, None)


def test_two_live_runs_do_not_push_each_other_out(tmp_path: Path):
    """A page asks for a turn as it last saw it, also when another live run was read since."""
    names = ("20000102-030000-000001", "20000102-030000-000002")
    logs = [tmp_path / name / "drost/example/1/events.jsonl" for name in names]
    for name, log in zip(names, logs, strict=True):
        log.parent.mkdir(parents=True)
        _ = log.write_bytes(line(Asked(time=START, turn=1)))
        save_summary(tmp_path / name, [result("drost/example", Status.INCOMPLETE)])
    with (
        exclusive(batch_lock(tmp_path / names[0]), wait=True),
        exclusive(batch_lock(tmp_path / names[1]), wait=True),
    ):
        library = Library(tmp_path)
        shown = found(library.run(names[0], "drost/example", 1)).timeline[0].revision
        _ = found(library.run(names[1], "drost/example", 1))
        with logs[0].open("ab") as file:
            _ = file.write(line(Call(time=START, turn=1, name="run", text="pass", language=Language.PYTHON)))
        assert found(library.find_turn(names[0], "drost/example", 1, 1, shown)).revision == shown
