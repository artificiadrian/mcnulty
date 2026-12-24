import io
import re
from pathlib import Path
from typing import Literal

import catalog
import httpx2
import pytest
from catalog import ProviderName
from openai import OpenAI
from pydantic import BaseModel, ValidationError

from mcnulty import cli
from mcnulty.agent import Limits
from mcnulty.cli import connect, parse_args, read_task
from mcnulty.kernel import Runtime
from mcnulty.model import RUN_HELP, TOOLS, Tool
from mcnulty.providers import PROVIDERS, Model, choose, deepinfra, openai
from mcnulty.worker import CALL_SECONDS, MAX_CALL_SECONDS, Script
from tests.responses import GPT_OSS, MESSAGE, MODEL, openai_client


def test_defaults_and_overrides():
    defaults = parse_args([])
    assert defaults.task is None
    assert defaults.prompt == Path("/task/prompt.md")
    assert defaults.out == Path("/out")
    assert defaults.limits == Limits()
    assert defaults.model == MODEL
    assert parse_args(["--effort", "high"]).model == choose(MODEL.id, "high")
    assert parse_args(["--effort", "low"]).model == Model(id=MODEL.id, effort="low")
    assert parse_args(["--model", GPT_OSS.id]).model == GPT_OSS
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
        ["--model", "deepinfra/gpt-6-luna"],
        ["--model", "deepinfra/openai/gpt-oss-120b", "--effort", "xhigh"],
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


@pytest.mark.parametrize("reply", ["42", "# Résultat\r\n\r\n42\n"])
def test_answer_goes_to_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes], reply: str
):
    def fake_openai(**_kwargs: object):
        message = MESSAGE | {"content": [{"type": "output_text", "text": reply}]}
        return openai_client({"output": [message]})

    monkeypatch.setattr(catalog, "HARNESS_MODEL_PATH", str(tmp_path / "absent.json"))
    monkeypatch.setenv("OPENAI_BASE_URL", "http://proxy.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(openai, "OpenAI", fake_openai)
    monkeypatch.setattr("sys.argv", ["mcnulty", "calculate", "--out", str(tmp_path / "out")])
    cli.main()
    output = capsysbinary.readouterr()
    assert output.out == (tmp_path / "out/workspace/report.md").read_bytes() == reply.encode()
    assert not (tmp_path / "out/answer.txt").exists()
    assert output.err == b"turn 1: answered, 110 tokens, $0.00\n"


def test_a_failed_model_request_stops_with_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    def refuse(_request: httpx2.Request):
        return httpx2.Response(401, json={"error": {"message": "Incorrect\nkey", "code": "invalid_api_key"}})

    def fake_openai(**_kwargs: object):
        http = httpx2.Client(transport=httpx2.MockTransport(refuse))
        return OpenAI(api_key="fixture", http_client=http)

    monkeypatch.setattr(catalog, "HARNESS_MODEL_PATH", str(tmp_path / "absent.json"))
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(openai, "OpenAI", fake_openai)
    monkeypatch.setattr("sys.argv", ["mcnulty", "calculate", "--out", str(tmp_path)])
    with pytest.raises(SystemExit, match=r"^model request failed: Error code: 401 ") as stopped:
        cli.main()
    # Python prints a text exit code to stderr and exits with 1.
    assert "\n" not in str(stopped.value.code)
    assert capsys.readouterr().out == ""
    assert (tmp_path / "stop_reason.txt").read_text(encoding="utf-8") == "error\n"


@pytest.mark.parametrize("linked", ["out", "workspace"])
def test_rejects_linked_folders_before_launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: str):
    other = tmp_path / "other"
    other.mkdir()
    out = tmp_path / "out"
    if linked == "workspace":
        out.mkdir()
        (out / "workspace").symlink_to(other)
    else:
        out.symlink_to(other)

    def unexpected(_model: Model):
        pytest.fail("unexpected model connection")

    monkeypatch.setattr(cli, "connect", unexpected)
    monkeypatch.setattr("sys.argv", ["mcnulty", "calculate", "--out", str(out)])
    with pytest.raises(OSError, match=linked):
        cli.main()
    assert not list(other.iterdir())


def test_missing_key_stops_before_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(catalog, "HARNESS_MODEL_PATH", str(tmp_path / "absent.json"))
    monkeypatch.delenv("DEEPINFRA_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="DEEPINFRA_API_KEY is not set"):
        _ = connect(GPT_OSS)


def test_model_access_reads_and_deletes_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Bench's file wins over the environment and is removed, so no shell can read the token from either."""
    path = tmp_path / "model.json"
    access = catalog.ProxyAccess(base_url="http://model-proxy:8000/openai/v1", key="run-token")
    config = catalog.HarnessModel(providers={ProviderName.OPENAI: access})
    _ = path.write_text(config.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(catalog, "HARNESS_MODEL_PATH", str(path))
    monkeypatch.setenv("OPENAI_BASE_URL", "http://env.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "env-key")
    assert cli.model_access(MODEL) == (access.base_url, access.key)
    assert not path.exists()


def test_mcnulty_has_terms_for_exactly_the_catalogs_models():
    """Prices live in `catalog`; McNulty adds only output limits and efforts."""
    ours = [f"{name}/{model}" for name, provider in PROVIDERS.items() for model in provider.models]
    assert sorted(ours) == sorted(catalog.model_ids())
    assert sorted(PROVIDERS) == sorted(catalog.PROVIDERS)


@pytest.mark.parametrize("model", [MODEL, GPT_OSS], ids=["openai", "deepinfra"])
def test_without_a_url_setting_the_catalog_decides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: Model
):
    provider = catalog.PROVIDERS[model.provider_name]
    monkeypatch.setattr(catalog, "HARNESS_MODEL_PATH", str(tmp_path / "absent.json"))
    monkeypatch.setenv(provider.key_variable, "fixture")
    monkeypatch.delenv(provider.url_variable, raising=False)
    assert cli.model_access(model) == (provider.base_url, "fixture")
    monkeypatch.setenv(provider.url_variable, "")
    assert cli.model_access(model) == (provider.base_url, "fixture")


SDK_EFFORTS = {ProviderName.OPENAI: openai.is_effort, ProviderName.DEEPINFRA: deepinfra.is_effort}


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


@pytest.mark.parametrize("tool", TOOLS, ids=[tool.name for tool in TOOLS])
def test_the_tool_schema_is_strict(tool: object):
    """OpenAI's strict mode needs every property required and no others allowed."""
    assert isinstance(tool, Tool)
    schema = StrictSchema.model_validate(tool.parameters)
    assert schema.required == list(schema.properties)


def test_the_tool_description_names_every_helper(tmp_path: Path):
    for name in Runtime(tmp_path).helpers():
        assert re.search(rf"\b{name}\b", RUN_HELP), name


def test_every_default_effort_is_accepted_and_shown(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        _ = parse_args(["--help"])
    # The help breaks lines at spaces and at hyphens in model names.
    shown = "".join(capsys.readouterr().out.split())
    for model_id in catalog.model_ids():
        model = choose(model_id)
        assert model.effort == model.terms.default_effort
        assert f"{model.effort}for{model_id}" in shown


def test_a_call_timeout_defaults_and_is_clamped():
    assert Script(code="", timeout=None).seconds == CALL_SECONDS
    assert Script(code="", timeout=10**9).seconds == MAX_CALL_SECONDS
