import io
from pathlib import Path

import pytest

from mcnulty import cli
from mcnulty.agent import Limits
from mcnulty.cli import connect, parse_args, read_task
from mcnulty.model import Model, ModelName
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
    monkeypatch.setenv("OPENAI_BASE_URL", "http://proxy.invalid/v1")
    monkeypatch.setattr(cli, "OpenAI", lambda: client_for({"output": [MESSAGE]}))
    monkeypatch.setattr("sys.argv", ["mcnulty", "calculate", "--out", str(tmp_path / "out")])
    cli.main()
    output = capsys.readouterr()
    assert output.out == "42\n"
    assert output.err == "turn 1: answered, 110 tokens, $0.00\n"


def test_each_provider_takes_its_own_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    groq = Model(name=ModelName.GPT_OSS_120B)
    with pytest.raises(SystemExit, match="GROQ_API_KEY is not set"):
        _ = connect(groq)
    monkeypatch.setenv("GROQ_API_KEY", "groq-key")
    with connect(groq) as client:
        assert (str(client.base_url), client.api_key) == ("https://api.groq.com/openai/v1/", "groq-key")
    # Bench's proxy takes every provider's models at one address.
    monkeypatch.setenv("OPENAI_BASE_URL", "http://model-proxy:8000/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "run-token")
    with connect(groq) as client:
        assert (str(client.base_url), client.api_key) == ("http://model-proxy:8000/v1/", "run-token")
