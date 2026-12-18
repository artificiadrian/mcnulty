import io
from pathlib import Path
from typing import Literal

import pytest
from groq import Groq
from pydantic import BaseModel, ValidationError

from mcnulty import cli
from mcnulty.agent import Limits
from mcnulty.cli import connect, parse_args, read_task
from mcnulty.kernel import LENGTH_BYTES, OUTPUT_BYTES
from mcnulty.model import TOOL, Terms
from mcnulty.providers import PROVIDERS, Model, ProviderName, groq, openai
from tests.responses import GROQ, MESSAGE, openai_client


def test_defaults_and_overrides():
    defaults = parse_args([])
    assert defaults.task is None
    assert defaults.prompt == Path("/task/prompt.md")
    assert defaults.out == Path("/out")
    assert defaults.limits == Limits()
    assert defaults.model == Model()
    assert parse_args(["--effort", "high"]).model == Model(effort="high")
    assert parse_args(["--model", GROQ.id]).model == Model(id=GROQ.id, effort="high")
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
        ["--model", "groq/openai/gpt-oss-120b", "--effort", "xhigh"],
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
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(openai, "OpenAI", lambda: openai_client({"output": [MESSAGE]}))
    monkeypatch.setattr("sys.argv", ["mcnulty", "calculate", "--out", str(tmp_path / "out")])
    cli.main()
    output = capsys.readouterr()
    assert output.out == "42\n"
    assert output.err == "turn 1: answered, 110 tokens, $0.00\n"


def test_missing_key_stops_before_the_run(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="GROQ_API_KEY is not set"):
        _ = connect(GROQ)


def test_prices():
    """Bench's proxy keeps its own copy of these prices, and the two must agree."""
    prices = {
        f"{name}/{model}": terms
        for name, provider in PROVIDERS.items()
        for model, terms in provider.models.items()
    }
    assert prices == {
        "openai/gpt-6-luna": Terms(
            128_000,
            (0.10, 0.01, 0.125, 0.50),
            ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
            "medium",
            long_context=272_000,
        ),
        "groq/openai/gpt-oss-120b": Terms(
            65_536, (0.15, 0.075, 0.15, 0.60), ("low", "medium", "high"), "high"
        ),
    }


def test_groq_base_url_is_the_api_base_url(monkeypatch: pytest.MonkeyPatch):
    base_urls: list[str] = []

    def client(base_url: str):
        base_urls.append(base_url)
        return Groq(api_key="fixture", base_url=base_url)

    monkeypatch.setattr(groq, "Groq", client)
    monkeypatch.setenv("GROQ_API_KEY", "fixture")
    monkeypatch.delenv("GROQ_BASE_URL", raising=False)
    with connect(GROQ):
        pass
    monkeypatch.setenv("GROQ_BASE_URL", "http://model-proxy:8000/groq/openai/v1")
    with connect(GROQ):
        pass
    assert base_urls == ["https://api.groq.com", "http://model-proxy:8000/groq"]
    monkeypatch.setenv("GROQ_BASE_URL", "https://api.groq.com")
    with pytest.raises(ValueError, match="must end with /openai/v1"), connect(GROQ):
        pass


SDK_EFFORTS = {ProviderName.OPENAI: openai.is_effort, ProviderName.GROQ: groq.is_effort}


def test_every_listed_effort_is_one_the_sdk_accepts():
    assert SDK_EFFORTS.keys() == PROVIDERS.keys()
    for name, provider in PROVIDERS.items():
        for terms in provider.models.values():
            assert all(map(SDK_EFFORTS[name], terms.efforts)), name


def test_limits_reject_unknown_fields():
    with pytest.raises(ValidationError, match="extra"):
        _ = Limits.model_validate({"turns": 3, "hours": 1})


class StrictSchema(BaseModel):
    required: list[str]
    properties: dict[str, object]
    additionalProperties: Literal[False]


def test_the_tool_schema_is_strict():
    """OpenAI's strict mode needs every property required and no others allowed."""
    schema = StrictSchema.model_validate(TOOL.parameters)
    assert schema.required == list(schema.properties)


def test_output_length_fits_the_header():
    assert OUTPUT_BYTES + 1 < 256**LENGTH_BYTES


def test_every_default_effort_is_accepted():
    for provider in PROVIDERS.values():
        for terms in provider.models.values():
            assert terms.default_effort in terms.efforts
    assert Model().effort == Model().terms.default_effort
