import io
import re
import shlex
from dataclasses import replace
from pathlib import Path
from typing import Literal, override

import httpx2
import pytest
from openai import OpenAI
from pydantic import BaseModel, ValidationError

from mcnulty import cli
from mcnulty.cli import describe_run, parse_args, read_access, read_task
from mcnulty.kernel.background import Jobs
from mcnulty.kernel.helpers import helpers
from mcnulty.kernel.runtime import Runtime
from mcnulty.limits import Limits
from mcnulty.providers.access import Access, HarnessModel
from mcnulty.providers.base import Effort, Provider, ProviderName
from mcnulty.providers.clients import connect
from mcnulty.providers.openai import client as openai
from mcnulty.providers.registry import PROVIDERS
from mcnulty.providers.selection import select
from mcnulty.terminal import Style, clock, dollars, fit, say
from mcnulty.tool import CALL_SECONDS, MAX_CALL_SECONDS, RUN, Script
from tests.responses import CHOICES, GPT_OSS, MESSAGE, MODEL, openai_client


def test_defaults_and_overrides():
    defaults = parse_args([], PROVIDERS)
    assert defaults.task is None
    assert defaults.prompt == Path("/task/instructions.md")
    assert defaults.out == Path("/out")
    assert defaults.limits == Limits()
    assert defaults.selection == MODEL
    assert parse_args(["--effort", "high"], PROVIDERS).selection == select(CHOICES, MODEL.id, Effort.HIGH)
    assert parse_args(["--effort", "low"], PROVIDERS).selection == replace(MODEL, effort=Effort.LOW)
    assert parse_args(["--model", GPT_OSS.id], PROVIDERS).selection == GPT_OSS
    assert parse_args(["--turns", "4"], PROVIDERS).limits == Limits(turns=4)
    assert parse_args(["--minutes", "30", "--usd", "2.5"], PROVIDERS).limits == Limits(minutes=30, usd=2.5)
    assert parse_args(["--prompt", "task", "--out", "out"], PROVIDERS).out == Path("out")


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
        _ = parse_args(args, PROVIDERS)
    assert error.value.code == 2


def test_an_invalid_limit_is_named_in_one_line(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        _ = parse_args(["--turns", "0"], PROVIDERS)
    assert capsys.readouterr().err.splitlines() == [
        "--turns: Input should be greater than 0",
        "Usage: mcnulty TASK",
        "Help: docker run --rm mcnulty:local --help",
    ]


@pytest.mark.parametrize(
    ("args", "problem"),
    [
        (
            ["--model", "gpt-6-luna"],
            "unknown model 'gpt-6-luna'. Did you mean openai/gpt-6-luna? Models: "
            + ", ".join(choice.id for choice in CHOICES),
        ),
        (
            ["--effort", "hgih"],
            "argument --effort: 'hgih' is not one of none, low, medium, high, xhigh, max. Did you mean high?",
        ),
        (["--compact-at", "0"], "argument --compact-at: '0' is not a whole number above 0"),
        (["--trun", "\x1b[2J"], r"unrecognized arguments: --trun"),
    ],
)
def test_a_wrong_option_is_named(capsys: pytest.CaptureFixture[str], args: list[str], problem: str):
    with pytest.raises(SystemExit):
        _ = parse_args(args, PROVIDERS)
    out, err = capsys.readouterr()
    assert out == ""
    assert err.splitlines()[0] == problem


def test_the_help_starts_with_an_example(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as stop:
        _ = parse_args(["--help"], PROVIDERS)
    assert stop.value.code == 0
    example, usage = capsys.readouterr().out.split("\n\n")[:2]
    assert usage == "usage: mcnulty TASK [options]"
    first, *command = example.replace("\\\n", " ").split("\n")
    assert first == "Example:"
    words = shlex.split("".join(command))
    chosen = parse_args(words[words.index("mcnulty:local") + 1 :], PROVIDERS)
    assert chosen.limits == Limits(minutes=30, usd=5)


@pytest.mark.parametrize(
    ("args", "code", "problem"),
    [
        ([], 2, "no task: give it as the first argument, or mount a file at /task/instructions.md"),
        (["-"], 2, "the task is empty"),
        ([" "], 2, "the task is empty"),
        (["--prompt", "{tmp}/none"], 1, "cannot read the task from {tmp}/none: No such file or directory. "),
        (["--prompt", "{tmp}"], 1, "cannot read the task from {tmp}: Is a directory. Give --prompt "),
        (["--prompt", "{tmp}/bytes"], 1, "cannot read the task from {tmp}/bytes: it is not UTF-8 text. "),
        (["hi", "--out", "{tmp}/used"], 1, "{tmp}/used/workspace/report.md: already exists. "),
        (["hi", "--out", "{tmp}/traced"], 1, "{tmp}/traced/trace.jsonl: already exists. "),
        (["hi", "--out", "{tmp}/bytes"], 1, "{tmp}/bytes/workspace: Not a directory. "),
        (["hi", "--out", "{tmp}/closed"], 1, "unusable output folder: {tmp}/closed"),
    ],
)
def test_a_run_that_cannot_start_says_why_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    args: list[str], code: int, problem: str,
):  # fmt: skip
    _ = (tmp_path / "bytes").write_bytes(b"\xff")
    for used in ("used/workspace/report.md", "traced/trace.jsonl"):
        (tmp_path / used).parent.mkdir(parents=True)
        (tmp_path / used).touch()
    (tmp_path / "closed/workspace").mkdir(parents=True)
    (tmp_path / "closed").chmod(0o500)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    monkeypatch.setattr("sys.argv", ["mcnulty", *(text.format(tmp=tmp_path) for text in args)])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    out, err = capsys.readouterr()
    assert out == ""
    assert problem.format(tmp=tmp_path) in err.splitlines()[0]
    assert stop.value.code == code
    assert len(err.splitlines()) == (3 if code == 2 else 1)


def test_a_broken_access_file_is_one_line(tmp_path: Path):
    path = tmp_path / "model.json"
    _ = path.write_text('{"providers": {"openai": {"key": "secret"}}}', encoding="utf-8")
    with pytest.raises(SystemExit, match=r"model\.json is unusable: .*base_url") as stop:
        _ = read_access(MODEL.provider, path, {})
    assert "secret" not in str(stop.value.code)


def test_lines_fit_the_terminal():
    path = "/out/a-folder-with-a-long-name/workspace/report.md"
    hostile = "one two three \x1b[2J\x9b four five six"
    assert fit(f"{hostile} {path}", None) == rf"one two three \x1b[2J\x9b four five six {path}"
    lines = fit(f"{hostile} {path}", 20).splitlines()
    assert lines[-1].strip() == path
    assert max(map(len, lines[:-1])) <= 20


class Screen(io.StringIO):
    @override
    def isatty(self):
        return True


@pytest.mark.parametrize(
    ("environ", "color"), [({}, True), ({"NO_COLOR": "1"}, False), ({"TERM": "dumb"}, False)]
)
def test_only_a_terminal_gets_color(monkeypatch: pytest.MonkeyPatch, environ: dict[str, str], color: bool):
    for name in ("NO_COLOR", "TERM"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    for stream, painted in ((Screen(), color), (io.StringIO(), False)):
        monkeypatch.setattr("sys.stderr", stream)
        say("Trace  /out/\x1b[2J", Style.DIM, {"/out/\x1b[2J": Style.CYAN})
        expected = (
            "\x1b[2mTrace  \x1b[0m\x1b[36m/out/\\x1b[2J\x1b[0m\n" if painted else "Trace  /out/\\x1b[2J\n"
        )
        assert stream.getvalue() == expected


def test_amounts():
    assert [clock(seconds) for seconds in (0, 65, 3725.9)] == ["0:00", "1:05", "1:02:05"]
    amounts = {0: "$0.0000", 0.00001: "<$0.0001", 0.0002: "$0.0002", 1.5: "$1.5000"}
    assert {usd: dollars(usd) for usd in amounts} == amounts


def test_the_start_names_model_effort_and_limits():
    assert describe_run(MODEL, Limits()) == "openai/gpt-6-luna, high effort, at most 200 turns"
    limits = Limits(turns=1, minutes=30, usd=2.5)
    assert describe_run(MODEL, limits).endswith("at most 1 turn, 30 minutes, $2.50")


def test_task_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    prompt = tmp_path / "instructions.md"
    _ = prompt.write_text("from the file", encoding="utf-8")
    assert (
        read_task(parse_args(["from the argument", "--prompt", str(prompt)], PROVIDERS))
        == "from the argument"
    )
    assert read_task(parse_args(["--prompt", str(prompt)], PROVIDERS)) == "from the file"
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin"))
    assert read_task(parse_args(["-"], PROVIDERS)) == "from stdin"


@pytest.mark.parametrize("reply", ["42", "# Résultat\r\n\r\n42\n"])
def test_answer_goes_to_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes], reply: str
):
    def fake_openai(**_kwargs: object):
        message = MESSAGE | {"content": [{"type": "output_text", "text": reply}]}
        return openai_client({"output": [message]})

    monkeypatch.setattr(cli, "HARNESS_MODEL_PATH", str(tmp_path / "absent.json"))
    monkeypatch.setenv("OPENAI_BASE_URL", "http://proxy.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(openai, "OpenAI", fake_openai)
    monkeypatch.setattr("sys.argv", ["mcnulty", "calculate", "--out", str(tmp_path / "out")])
    cli.main()
    output = capsysbinary.readouterr()
    assert output.out == (tmp_path / "out/workspace/report.md").read_bytes() == reply.encode()
    assert not (tmp_path / "out/answer.txt").exists()
    assert re.sub(r"\d:\d\d", "0:00", output.err.decode()).splitlines() == [
        "openai/gpt-6-luna, high effort, at most 200 turns",
        "  turn 1    0:00   <$0.0001   done",
        "",
        f"Report  {tmp_path / 'out/workspace/report.md'}",
        f"Trace   {tmp_path / 'out/trace.jsonl'}",
    ]


def test_a_failed_model_request_stops_with_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    def refuse(_request: httpx2.Request):
        return httpx2.Response(401, json={"error": {"message": "Incorrect\nkey", "code": "invalid_api_key"}})

    def fake_openai(**_kwargs: object):
        http = httpx2.Client(transport=httpx2.MockTransport(refuse))
        return OpenAI(api_key="fixture", http_client=http)

    monkeypatch.setattr(cli, "HARNESS_MODEL_PATH", str(tmp_path / "absent.json"))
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

    def unexpected(*_args: object):
        pytest.fail("unexpected model connection")

    monkeypatch.setattr(cli, "connect", unexpected)
    monkeypatch.setattr("sys.argv", ["mcnulty", "calculate", "--out", str(out)])
    with pytest.raises(SystemExit, match=f"{linked}: is a link"):
        cli.main()
    assert not list(other.iterdir())


def test_missing_key_stops_before_the_run(tmp_path: Path):
    with pytest.raises(SystemExit, match="DEEPINFRA_API_KEY is not set"):
        _ = read_access(GPT_OSS.provider, tmp_path / "absent.json", {})


def test_access_reads_and_deletes_the_file(tmp_path: Path):
    """Bench's file wins over the environment and is removed, so no shell can read the token from either."""
    path = tmp_path / "model.json"
    proxy = Access(base_url="http://model-proxy:8000/openai/v1", key="run-token")
    _ = path.write_text(
        HarnessModel(providers={ProviderName.OPENAI: proxy}).model_dump_json(), encoding="utf-8"
    )
    environ = {"OPENAI_BASE_URL": "http://env.invalid/v1", "OPENAI_API_KEY": "env-key"}
    assert read_access(MODEL.provider, path, environ) == proxy
    assert not path.exists()


@pytest.mark.parametrize("provider", PROVIDERS, ids=[provider.name for provider in PROVIDERS])
def test_without_a_url_setting_the_provider_decides(tmp_path: Path, provider: Provider):
    expected = Access(base_url=provider.base_url, key="fixture")
    for unset in ({}, {provider.url_variable: ""}):
        environ = {provider.key_variable: "fixture"} | unset
        assert read_access(provider, tmp_path / "absent.json", environ) == expected
    with connect(provider, expected) as respond:
        assert callable(respond)


def test_limits_reject_unknown_fields():
    with pytest.raises(ValidationError, match="extra"):
        _ = Limits.model_validate({"turns": 3, "hours": 1})


class StrictSchema(BaseModel):
    required: list[str]
    properties: dict[str, object]
    additionalProperties: Literal[False]


def test_the_tool_schema_is_strict():
    """OpenAI's strict mode needs every property required and no others allowed."""
    schema = StrictSchema.model_validate(RUN.parameters)
    assert schema.required == list(schema.properties)


def test_the_tool_description_names_every_helper(tmp_path: Path):
    runtime = Runtime()
    for name in helpers(runtime, Jobs(runtime, tmp_path, 0)):
        assert re.search(rf"\b{name}\b", RUN.description), name


def test_every_default_effort_is_accepted_and_shown(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        _ = parse_args(["--help"], PROVIDERS)
    # The help breaks lines at spaces and at hyphens in model names.
    shown = "".join(capsys.readouterr().out.split())
    for choice in CHOICES:
        assert f"{choice.model.default_effort}for{choice.id}" in shown


def test_a_call_timeout_defaults_and_is_clamped():
    assert Script(code="", timeout=None).seconds == CALL_SECONDS
    assert Script(code="", timeout=10**9).seconds == MAX_CALL_SECONDS
