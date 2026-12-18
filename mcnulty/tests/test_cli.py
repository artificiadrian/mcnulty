import io
from pathlib import Path

import pytest

from mcnulty import cli
from mcnulty.agent import Limits
from mcnulty.cli import connect, parse_args, read_task
from mcnulty.model import Terms
from mcnulty.providers import PROVIDERS, Model
from tests.responses import GROQ, MESSAGE, MODEL, openai_client


def test_defaults_and_overrides():
    defaults = parse_args([])
    assert defaults.task is None
    assert defaults.prompt == Path("/task/prompt.md")
    assert defaults.out == Path("/out")
    assert defaults.limits == Limits()
    assert defaults.model == Model()
    assert parse_args(["--effort", "high"]).model == Model(effort="high")
    assert parse_args(["--model", GROQ.id]).model == GROQ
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
        ["--model", "gpt-6-luna"],
        ["--model", "groq/gpt-6-luna"],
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
    # Bench's proxy needs the whole id to find the provider.
    monkeypatch.setattr(cli, "OpenAI", lambda: openai_client({"output": [MESSAGE]}, name=MODEL.id))
    monkeypatch.setattr("sys.argv", ["mcnulty", "calculate", "--out", str(tmp_path / "out")])
    cli.main()
    output = capsys.readouterr()
    assert output.out == "42\n"
    assert output.err == "turn 1: answered, 110 tokens, $0.00\n"


def test_each_provider_takes_its_own_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="GROQ_API_KEY is not set"):
        _ = connect(GROQ)
    monkeypatch.setenv("GROQ_API_KEY", "groq-key")
    with connect(GROQ) as endpoint:
        client = endpoint.client
        assert (str(client.base_url), client.api_key) == ("https://api.groq.com/openai/v1/", "groq-key")
        assert endpoint.model == "openai/gpt-oss-120b"
    # Bench's proxy takes every provider's models at one address, by their whole ids.
    monkeypatch.setenv("OPENAI_BASE_URL", "http://model-proxy:8000/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "run-token")
    with connect(GROQ) as endpoint:
        client = endpoint.client
        assert (str(client.base_url), client.api_key) == ("http://model-proxy:8000/v1/", "run-token")
        assert endpoint.model == "groq/openai/gpt-oss-120b"


def test_prices():
    """Bench's proxy keeps its own copy of these prices, and the two must agree."""
    prices = {
        f"{name}/{model}": terms
        for name, provider in PROVIDERS.items()
        for model, terms in provider.models.items()
    }
    assert prices == {
        "openai/gpt-6-luna": Terms(128_000, (0.10, 0.01, 0.125, 0.50), long_context=272_000),
        "groq/openai/gpt-oss-120b": Terms(65_536, (0.15, 0.075, 0.15, 0.60)),
    }
