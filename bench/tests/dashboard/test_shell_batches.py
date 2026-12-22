"""The dashboard reads batches written before the shell-tool and Bench branches came together."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from bench.capture.events import Language
from bench.capture.model_events import arguments_text
from bench.dashboard.report import Library, read_events
from bench.dashboard.story import tell
from bench.locks import batch_lock, exclusive
from bench.results import SUMMARY, write_json
from bench.suites.base import Answer

PLANNED = dict(
    task="drost/example",
    attempt=1,
    status="incomplete",
    grade=None,
    submitted=None,
    detail="",
    seconds=0,
    exit_code=None,
)


def test_sequential_batch_during_and_after_run(tmp_path: Path):
    folder = tmp_path / "20261220-120000-000000"
    run = folder / "drost/example/1"
    run.mkdir(parents=True)
    write_json(folder / "summary.json", [PLANNED])
    summary = (folder / "summary.json").read_bytes()
    lines = [
        dict(kind="preparing"),
        dict(kind="asked", turn=1),
        dict(kind="replied", turn=1, usd=0.1, total_usd=0.1, input_tokens=3, output_tokens=2),
        dict(kind="thought", text="Check the sum"),
        dict(kind="call", name="run_shell", text="echo 42", language="shell"),
        dict(kind="output", text="42"),
        dict(kind="asked", turn=2),
        dict(kind="replied", turn=2, usd=0.1, total_usd=0.2, input_tokens=5, output_tokens=3),
        dict(kind="answer", text="42"),
    ]
    text = "".join(json.dumps(dict(time="2026-12-20T12:00:00Z", **line)) + "\n" for line in lines)
    (run / "events.jsonl").write_text(text, encoding="utf-8")
    library = Library(tmp_path)
    with exclusive(batch_lock(folder), wait=True):
        [batch] = library.batches()
        assert batch.live
        detail = library.run(batch.name, "drost/example", 1)
        assert detail
        assert detail.run.status == "running"
        assert detail.run.has_flag
        assert not detail.run.facts.coverage
        first = library.find_turn(batch.name, "drost/example", 1, 1)
        assert first
        assert first.thought == "Check the sum"
        assert first.steps[0].call
        assert first.steps[0].call.name == "run_shell"
        assert len(first.steps) == 1
        assert first.steps[0].output == "42"
        second = library.find_turn(batch.name, "drost/example", 1, 2)
        assert second
        assert second.answer == "42"
    write_json(run / "result.json", PLANNED | dict(status="pass", grade="pass", submitted=True, exit_code=0))
    [completed] = library.batches()
    assert not completed.live
    assert completed.scores[0].solved == 1
    assert (folder / "summary.json").read_bytes() == summary


def test_missing_probe_count_preserves_the_other_proxy_counts():
    counts = dict(capacity=2, log_unavailable=1, budget=0)
    [row] = SUMMARY.validate_python([PLANNED | dict(proxy=counts)])
    assert row.proxy
    assert row.proxy.model_dump() == counts | dict(probes=None)


def test_suite_declaration_only_fills_omitted_answer_types():
    [row] = SUMMARY.validate_python([PLANNED | dict(task="arithmetic/sample")])
    assert row.answer == Answer.TEXT
    [explicit] = SUMMARY.validate_python([PLANNED | dict(answer="none")])
    assert explicit.answer == Answer.NONE
    for changes in (dict(task="unknown/example"), dict(answer="bad"), dict(answer=None)):
        with pytest.raises(ValidationError):
            SUMMARY.validate_python([PLANNED | changes])


def test_orphan_detail_is_marked():
    line = b'{"kind":"answer","time":"2026-12-20T12:00:00Z","text":"42"}'
    assert tell(read_events([line], live=True)).coverage == ("Unassigned reply detail",)


def test_the_declared_tool_gives_the_text_and_its_language():
    args = '{"command":"echo 42","timeout":null}'
    assert arguments_text("run_shell", args) == ("echo 42", Language.SHELL)
    assert arguments_text("run_python", args) == (args, None)
    assert arguments_text("run", args) == (args, None)
    assert arguments_text("run", '{"code":"sh(\'id\')","timeout":null}') == ("sh('id')", Language.PYTHON)
    assert arguments_text("other", args) == (args, None)
    assert arguments_text("run_shell", '{"command":1}') == ('{"command":1}', None)
    assert arguments_text("run_shell", "invalid") == ("invalid", None)
