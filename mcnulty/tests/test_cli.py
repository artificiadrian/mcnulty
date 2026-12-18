import io
from pathlib import Path

import pytest

from mcnulty import cli
from mcnulty.agent import Limits
from mcnulty.cli import parse_args, read_task
from mcnulty.model import Model
from tests.responses import MESSAGE, client_for


def test_defaults_and_overrides():
    defaults = parse_args([])
    assert defaults.task is None
    assert defaults.prompt == Path("/task/prompt.md")
    assert defaults.out == Path("/out")
    assert defaults.limits == Limits()
    assert defaults.model == Model()
    assert parse_args(["--effort", "high"]).model == Model(effort="high")
    assert parse_args(["--turns", "4"]).limits == Limits(turns=4)
    assert parse_args(["--minutes", "30", "--usd", "2.5"]).limits == Limits(minutes=30, usd=2.5)
    assert parse_args(["--prompt", "task", "--out", "out"]).out == Path("out")


@pytest.mark.parametrize(
    "args",
    [
        ["--turns", "0"],
        ["--turns", "-1"],
        ["--minutes", "0"],
        ["--usd", "-1"],
        ["--model", "unknown"],
        ["--effort", "unknown"],
    ],
)
def test_invalid_options(args: list[str]):
    with pytest.raises(SystemExit) as error:
        _ = parse_args(args)
    assert error.value.code == 2


def test_task_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    prompt = tmp_path / "prompt.md"
    _ = prompt.write_text("from the file", encoding="utf-8")
    assert read_task(parse_args(["from the argument", "--prompt", str(prompt)])) == "from the argument"
    assert read_task(parse_args(["--prompt", str(prompt)])) == "from the file"
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin"))
    assert read_task(parse_args(["-"])) == "from stdin"


def test_answer_goes_to_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(cli, "OpenAI", lambda: client_for({"output": [MESSAGE]}))
    monkeypatch.setattr("sys.argv", ["mcnulty", "calculate", "--out", str(tmp_path / "out")])
    cli.main()
    output = capsys.readouterr()
    assert output.out == "42\n"
    assert output.err == "turn 1: answered, 110 tokens, $0.00\n"
