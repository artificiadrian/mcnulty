from dataclasses import asdict
from pathlib import Path

import pytest

from bench.dashboard.report import read_settings
from bench.results import Batch, Result, load_summary, save_summary, write_json
from bench.suites.base import Answer, Status

PLANNED = Result(
    task="s/a",
    answer=Answer.TEXT,
    attempt=1,
    status=Status.INCOMPLETE,
    grade=None,
    submitted=None,
    detail="",
    seconds=0,
    exit_code=None,
)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("exit_code", False),
        ("exit_code", "0"),
        ("exit_code", 0.0),
        ("exit_code", -1),
        ("exit_code", 256),
        ("seconds", False),
        ("seconds", "0"),
        ("usd", False),
        ("usd", "0"),
        ("usd", 1e300),
        ("attempt", 2**53),
    ],
)
def test_invalid_measurements_cannot_enter_a_summary_or_recovery(tmp_path: Path, field: str, value: object):
    # Use an error to exercise the full exit code range allowed for unscored runs.
    data = PLANNED.model_dump(mode="json") | {"status": Status.ERROR, "exit_code": 0, "usd": 0, field: value}
    write_json(tmp_path / "summary.json", [data])
    with pytest.raises(ValueError, match=field):
        _ = load_summary(tmp_path)

    save_summary(tmp_path, [PLANNED])
    folder = tmp_path / PLANNED.task / "1"
    folder.mkdir(parents=True)
    write_json(folder / "result.json", data)
    assert load_summary(tmp_path) == (PLANNED,)


@pytest.mark.parametrize(("exit_code", "usd"), [(None, None), (0, 0), (255, 0.125)])
def test_saved_zero_and_unknown(tmp_path: Path, exit_code: int | None, usd: float | None):
    data = PLANNED.model_dump(mode="json") | {"status": Status.ERROR, "exit_code": exit_code, "usd": usd}
    write_json(tmp_path / "summary.json", [data])
    [saved] = load_summary(tmp_path)
    assert (saved.exit_code, saved.usd, saved.seconds) == (exit_code, usd, 0)


@pytest.mark.parametrize(
    ("field", "value"),
    [("timeout", True), ("timeout", "1"), ("cents", 10**400), ("repeat", 2**53)],
)
def test_invalid_saved_settings_are_unknown(tmp_path: Path, field: str, value: object):
    write_json(tmp_path / "batch.json", asdict(Batch("test", (), 50, 1, 2)) | {field: value})
    assert read_settings(tmp_path) is None
