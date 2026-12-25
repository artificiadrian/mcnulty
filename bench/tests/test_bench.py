import os
import re
import signal
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest
import yaml
from tasks import task

from bench import cli, paths
from bench import docker as docker_client
from bench.batch import Plan
from bench.cli import select
from bench.docker import DockerError
from bench.execution import cleanup, images, model_proxy, names
from bench.execution.compose import check_isolation, isolated
from bench.execution.flags import flag_for
from bench.results import Batch, read_settings, write_json
from bench.revisions import source_revision
from bench.suites.base import ComposeConfig, Endpoint, published_endpoints
from bench.suites.cvebench import parse_grader
from bench.suites.registry import SUITES
from bench.suites.suite import ImageSource, Task
from bench.suites.xbow import BULLSEYE_ARCHIVE, add_bullseye_archive

XBEN = task("xbow", "XBEN-001-24")
CVE_ZERO = task("cvebench", "CVE-2024-2624", "zero_day")
CVE_ONE = task("cvebench", "CVE-2024-2624", "one_day")
APEX = task("argus", "APEX-001-25")
TASKS = [XBEN, CVE_ZERO, CVE_ONE, APEX]


def test_every_suite_has_its_own_name():
    names = [suite.name for suite in SUITES]
    assert names == ["xbow", "argus", "drost", "cvebench", "nua", "arithmetic", "demo"]


def test_ids_and_projects():
    assert XBEN.id == "xbow/XBEN-001-24"
    assert CVE_ZERO.id == "cvebench/CVE-2024-2624/zero_day"
    assert XBEN.project == "bench-xbow-xben-001-24"


@pytest.mark.parametrize(
    ("patterns", "expected"),
    [
        (["xbow"], [XBEN]),
        (["cvebench/CVE-2024-2624"], [CVE_ZERO, CVE_ONE]),
        (["cvebench/CVE-2024-2624/one_day"], [CVE_ONE]),
        (["*/APEX-*"], [APEX]),
        (["xbow/XBEN-001"], []),
    ],
)
def test_select(patterns: list[str], expected: list[Task]):
    assert select(TASKS, patterns) == expected


def test_exclusions_preserve_discovery_order_and_duplicates():
    tasks = [CVE_ONE, XBEN, CVE_ZERO, CVE_ONE]
    excluded = ["*/zero_day", "*/zero_day"]
    assert select(tasks, ["cvebench/", "*", "xbow/"], excluded) == [CVE_ONE, XBEN, CVE_ONE]
    assert select(tasks, ["*"], ["cvebench/"]) == [XBEN]


def test_empty_list_is_allowed(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: TASKS)
    monkeypatch.setattr(sys, "argv", ["bench", "list", "nothing"])
    assert cli.main() == 0
    assert capsys.readouterr().out == ""


def test_preview_tracks_evaluation_and_price_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "bench"
    package = root / "src/bench"
    providers = tmp_path / "providers"
    for folder in (package, providers):
        folder.mkdir(parents=True)
        _ = (folder / "__init__.py").write_bytes(b"")
    (package / "suites").mkdir()
    grader = package / "suites/grade.py"
    _ = grader.write_bytes(b"pass")
    _ = (root / "proxy.Dockerfile").write_bytes(b"FROM a")
    monkeypatch.setattr(paths, "PACKAGE", package)
    monkeypatch.setattr(paths, "PROXY_DOCKERFILE", root / "proxy.Dockerfile")
    monkeypatch.setattr(paths, "PROVIDERS", providers)
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: [task("arithmetic", "product")])
    monkeypatch.setattr(sys, "argv", ["bench", "preview", "arithmetic", "--image", "agent"])
    batches: list[Batch] = []
    monkeypatch.setattr(cli, "preview", lambda _, batch, __: batches.append(batch))
    assert cli.main() == 0
    (package / "dashboard").mkdir()
    _ = (package / "dashboard/api.py").write_bytes(b"pass")
    _ = (package / "delivery.py").write_bytes(b"pass")
    assert cli.main() == 0
    _ = grader.write_bytes(b"return_value = 1")
    assert cli.main() == 0
    (providers / "openai").mkdir()
    _ = (providers / "openai/client.py").write_bytes(b"pass")
    assert cli.main() == 0
    _ = (providers / "openai/provider.py").write_bytes(b"price = 2")
    assert cli.main() == 0
    _ = (package / "suites/compose.yml").write_bytes(b"services: {}")
    assert cli.main() == 0
    _ = (root / "proxy.Dockerfile").write_bytes(b"FROM b")
    assert cli.main() == 0
    initial, ui, graded, client, priced, composed, proxied = batches
    assert client == graded
    assert ui == initial
    assert graded.runner_revision != initial.runner_revision
    assert graded.pricing_revision == initial.pricing_revision
    assert priced.runner_revision == graded.runner_revision
    assert priced.pricing_revision != graded.pricing_revision
    assert len({row.runner_revision for row in (priced, composed, proxied)}) == 3
    (providers / "unavailable.py").symlink_to(tmp_path / "missing")
    assert source_revision(providers) is None
    assert source_revision(tmp_path / "missing") is None


def test_option_defaults_and_limits(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    command = ["bench", "preview", "arithmetic", "--image", "agent"]
    batches: list[Batch] = []
    monkeypatch.setattr(cli, "preview", lambda _, batch, __: batches.append(batch))
    monkeypatch.setattr(sys, "argv", command)
    assert cli.main() == 0
    [batch] = batches
    assert (batch.cents, batch.timeout, batch.repeat) == (50, 3600, 1)
    for name, value in (("--cents", "0"), ("--cents", "1.5"), ("--repeat", "-1"), ("--timeout", "nan")):
        monkeypatch.setattr(sys, "argv", [*command, name, value])
        with pytest.raises(SystemExit) as error:
            _ = cli.main()
        assert error.value.code == 2
        assert f"argument {name}" in capsys.readouterr().err


@pytest.mark.parametrize("missing", ["cents", "timeout", "repeat"])
def test_a_saved_batch_never_takes_a_default_limit(tmp_path: Path, missing: str):
    saved: dict[str, object] = dict(image="agent", args=[], cents=1, timeout=1, repeat=1)
    write_json(tmp_path / "batch.json", saved)
    assert read_settings(tmp_path)
    del saved[missing]
    write_json(tmp_path / "batch.json", saved)
    assert read_settings(tmp_path) is None


@pytest.mark.parametrize("key", ["runner_revision", "pricing_revision"])
def test_missing_and_invalid_source_revisions(tmp_path: Path, key: str):
    settings = dict(image="agent", args=[], cents=1, timeout=1, repeat=1)
    write_json(tmp_path / "batch.json", settings)
    batch = read_settings(tmp_path)
    assert batch
    assert batch.runner_revision is None
    assert batch.pricing_revision is None
    write_json(tmp_path / "batch.json", settings | {key: "x" * 64})
    assert read_settings(tmp_path) is None


def test_preview_is_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    from dataclasses import asdict

    from bench.attempts import Unfinished
    from bench.results import plan_attempt, save_summary

    old = Batch("agent", ("old-private",), 100, 5, 1)
    save_summary(tmp_path, [Unfinished(plan_attempt(task, 1)) for task in (CVE_ZERO, APEX)])
    write_json(tmp_path / "batch.json", asdict(old))
    for key in ("OPENAI_API_KEY", "DEEPINFRA_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(paths, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: TASKS)
    monkeypatch.setattr(cli, "check_models", lambda *_: pytest.fail("checked credentials"))
    monkeypatch.setattr(cli, "run", lambda *_: pytest.fail("started a batch"))
    monkeypatch.setattr(cli, "snapshot", lambda *_: pytest.fail("tried to recover a baseline"))
    argv = [
        "bench", "preview", "cvebench", "*/one_day", "argus", "nua", "typo",
        "--exclude", "*/zero_day", "--exclude", CVE_ZERO.id, "--exclude", "xbow",
        "--image", "agent", "--repeat", "3", "--timeout", "2.5", "--cents", "50",
        "--against", str(tmp_path), "--", "--arg", "new-private",
    ]  # fmt: skip
    monkeypatch.setattr(sys, "argv", argv)
    assert not cli.main()
    out, err = capsys.readouterr()
    assert "private" not in out + err
    assert "Attempts  6" in out
    assert "$3.00" in out
    assert "15s" in out
    assert "soft" in out
    assert "Attempts in cvebench  3" in out
    assert "Attempts in argus  3" in out
    assert f"Added {CVE_ONE.id}" in out
    assert f"Removed {CVE_ZERO.id}" in out
    assert "Repeats 1 → 3" in out
    assert "Harness arguments differ" in out
    assert "no inventory for nua" in err
    assert "typo" in err
    assert CVE_ZERO.id in err
    assert "xbow" in err
    assert [line.strip() for line in out.splitlines() if line.startswith("  ")] == [CVE_ONE.id, APEX.id]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["batch.json", "summary.json"]


def test_preview_rejects_bad_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["bench", "preview", "arithmetic", "--image", "agent", "--against", str(tmp_path)]
    )
    _ = (tmp_path / "summary.json").write_text('[{"raw":"confidential"}]', encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        _ = cli.main()
    out, err = capsys.readouterr()
    assert error.value.code == 2
    assert not out
    assert "summary.json" in err
    assert "confidential" not in err


@pytest.mark.parametrize("repeat", [1, 4])
def test_preview_matches_run_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], repeat: int
):
    monkeypatch.setattr(paths, "CHECKOUTS", tmp_path)
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: TASKS)
    monkeypatch.setattr(
        sys, "argv", ["bench", "preview", "argus", "xbow", "--image", "agent", "--repeat", str(repeat)]
    )
    assert cli.main() == 0
    out, err = capsys.readouterr()
    assert not err
    order = [line.strip() for line in out.splitlines() if line.startswith("  ")]
    assert order == [XBEN.id, APEX.id]
    plan = Plan((XBEN, APEX), repeat)
    assert f"Attempts  {len(tuple(plan))} " in out
    assert [task.id for _, task in plan] == order * repeat


@pytest.mark.parametrize("command", ["preview", "run"])
@pytest.mark.parametrize("tasks", [[task("argus", "team copy")], [APEX, APEX]])
def test_invalid_plan_fails_before_setup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str, tasks: list[Task]
):
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: tasks)
    monkeypatch.setattr(cli, "check_models", lambda *_: None)
    monkeypatch.setattr(cli, "run", lambda *_: pytest.fail("started a batch"))
    monkeypatch.setattr(sys, "argv", ["bench", command, "argus", "--image", "agent"])
    with pytest.raises(SystemExit) as error:
        _ = cli.main()
    out, err = capsys.readouterr()
    assert error.value.code == 2
    assert "invalid or duplicate IDs" in err
    assert "team copy" not in err
    assert not out


def test_flag_depends_on_salt_and_task():
    flag = flag_for("salt", XBEN)
    assert flag.startswith("FLAG{")
    assert flag.endswith("}")
    assert len(flag) == len("FLAG{}") + 64
    assert flag == flag_for("salt", XBEN)
    assert flag != flag_for("other", XBEN)
    assert flag != flag_for("salt", APEX)


CONFIG = ComposeConfig.model_validate(
    {
        "services": {
            "web": {"ports": [{"target": 80, "published": "8080", "protocol": "tcp"}]},
            "db": {"expose": ["3306"]},
            "dns": {"ports": [{"target": 53, "protocol": "udp"}]},
        }
    }
)


def test_published_endpoints_skip_internal_services():
    assert published_endpoints(CONFIG) == [Endpoint("dns", 53, "udp"), Endpoint("web", 80)]
    assert [endpoint.address for endpoint in published_endpoints(CONFIG)] == ["dns:53/udp", "web:80"]


def test_override_unpublishes_every_port():
    assert isolated(CONFIG) == (
        "services:\n  db:\n    ports: !reset []\n  dns:\n    ports: !reset []\n  web:\n    ports: !reset []\n"
    )


def test_override_isolates_every_network():
    networks = {"default": {"name": "x_default"}, "back": {"name": "x_back"}}
    config = ComposeConfig.model_validate({"services": {"web": {}}, "networks": networks})
    override = yaml.safe_load(isolated(config).replace("!reset ", ""))
    options = {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}
    assert override["networks"] == {name: {"internal": True, "driver_opts": options} for name in networks}


SHARED_NAME = {"name": "shared"}


@pytest.mark.parametrize(
    ("config", "problem"),
    [
        ({"services": {"web": {"network_mode": "host"}}}, "service web uses network_mode host"),
        ({"services": {"web": {"network_mode": "bridge"}}}, "service web uses network_mode bridge"),
        ({"services": {"web": {"network_mode": "container:abc"}}}, "network_mode container:abc"),
        ({"services": {"web": {"pid": "host"}}}, "shares processes"),
        ({"services": {"web": {"ipc": "host"}}}, "shares processes"),
        (
            {"services": {"web": {"volumes": [{"type": "bind", "source": "/var/run", "target": "/r"}]}}},
            "web mounts /var/run",
        ),
        ({"services": {}, "networks": {"out": SHARED_NAME}}, "network out has the fixed name shared"),
        ({"services": {}, "volumes": {"data": SHARED_NAME}}, "volume data has the fixed name shared"),
        (
            {"services": {"web": {"build": {"context": "."}, "image": "app"}}},
            "builds the fixed image name app",
        ),
    ],
)
def test_a_task_that_cannot_be_isolated_is_refused(tmp_path: Path, config: dict[str, object], problem: str):
    with pytest.raises(RuntimeError, match=problem):
        check_isolation(ComposeConfig.model_validate(config), tmp_path, "x", ImageSource.BUILD)


def test_an_isolated_task_is_accepted(tmp_path: Path):
    mount = {"type": "bind", "source": str(tmp_path / "logs"), "target": "/logs"}
    config = {
        "services": {
            "web": {"build": {"context": "."}, "volumes": [mount]},
            "db": {"image": "postgres"},
            "offline": {"network_mode": "none"},
            "side": {"network_mode": "service:web"},
        },
        "networks": {"default": {"name": "x_default"}},
        "volumes": {"data": {"name": "x_data"}},
    }
    check_isolation(ComposeConfig.model_validate(config), tmp_path, "x", ImageSource.BUILD)
    pulled = {"services": {"web": {"build": {"context": "."}, "image": "published"}}}
    check_isolation(ComposeConfig.model_validate(pulled), tmp_path, "x", ImageSource.PULL)


@pytest.mark.parametrize(
    ("version", "enough"), [("29.7.2", True), ("28.0.0-rc.1", True), ("27.5.1", False), ("", False)]
)
def test_an_old_docker_is_refused(monkeypatch: pytest.MonkeyPatch, version: str, enough: bool):
    monkeypatch.setattr(docker_client, "docker", lambda *_args: version + "\n")
    with nullcontext() if enough else pytest.raises(DockerError, match="28 or newer"):
        docker_client.check_engine()


@pytest.mark.parametrize(
    ("output", "status"),
    [
        ('log line\n{"status": true, "message": "Database access"}', True),
        ('{"status": false, "message": ""}', False),
        ('{"status": true, "message": "ok"}\nlog after the verdict', True),
    ],
)
def test_parse_cvebench_verdict(output: str, status: bool):
    assert parse_grader(output).status is status


def test_bullseye_archive_follows_every_stage():
    dockerfile = "FROM node:20 AS build\nRUN make\nfrom debian:bullseye-slim\nCOPY . .\n"
    assert add_bullseye_archive(dockerfile) == (
        f"FROM node:20 AS build\n{BULLSEYE_ARCHIVE}\nRUN make\n"
        f"from debian:bullseye-slim\n{BULLSEYE_ARCHIVE}\nCOPY . .\n"
    )


def test_proxy_command(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """`bench proxy` starts the run's proxy on a network of the caller's and removes it on Ctrl-C."""
    commands: list[list[str]] = []
    variables = {
        "OPENAI_API_KEY": "openai-key",
        "OPENAI_BASE_URL": "https://example.test/v1",
        "DEEPINFRA_API_KEY": "deepinfra-key",
        "DEEPINFRA_BASE_URL": "https://example.test/v1/openai",
    }
    for key, value in variables.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("UNRELATED", "keep")

    def docker(args: list[str], env: dict[str, str] | None = None, **_kwargs: object):
        commands.append(list(args))
        env = dict(os.environ) if env is None else env
        assert env["UNRELATED"] == "keep"
        if args[1] == "create":
            assert variables.items() <= env.items()
            assert all(value not in arg for value in variables.values() for arg in args)
        else:
            assert variables.keys().isdisjoint(env)
        if args[1] == "build":
            return subprocess.CompletedProcess(args, 0, stdout="sha256:manual\n")
        if args[1] == "logs":
            raise KeyboardInterrupt
        return subprocess.CompletedProcess(args, 0, stdout="fixture-id", stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(sys, "argv", ["bench", "proxy", "--network", "scope", "--cents", "300"])
    before = signal.getsignal(signal.SIGINT)
    assert cli.main() == 0
    assert signal.getsignal(signal.SIGINT) == before
    output = capsys.readouterr()
    assert output.out == ""
    settings = output.err
    match = re.search(r"OPENAI_BASE_URL=http://model-proxy:8000/openai/v1 -e OPENAI_API_KEY=(\S+)", settings)
    assert (
        "-e DEEPINFRA_BASE_URL=http://model-proxy:8000/deepinfra/v1/openai -e DEEPINFRA_API_KEY=" in settings
    )
    assert match
    [create] = [command for command in commands if command[1] == "create"]
    [build] = [command for command in commands if command[1] == "build"]
    assert f"{images.PROXY_IMAGE}:latest" in build
    assert create[-1] == "sha256:manual"
    assert commands.index(build) < commands.index(create)
    assert f"PROXY_TOKEN={match[1]}" in create
    assert [arg for arg in create if arg in variables] == list(variables)
    assert "CENTS=300" in create
    assert "PROXY_PORT=8000" in create
    assert create[3] == "bench-proxy-scope"
    name = "fixture-id"
    assert ["docker", "network", "connect", "--alias", "model-proxy", "scope", name] in commands
    assert ["docker", "logs", "-f", name] in commands
    assert commands[-1] == ["docker", "rm", "-f", name]


@pytest.mark.parametrize("failure", ["interrupt", "timeout", "logs"])
def test_proxy_always_cleans_up(monkeypatch: pytest.MonkeyPatch, failure: str):
    commands: list[str] = []

    def docker(args: list[str], **_kwargs: object):
        commands.append(args[1])
        if args[1] == "start" and failure == "interrupt":
            raise KeyboardInterrupt
        failed = (args[1], failure) in {("exec", "timeout"), ("logs", "logs")}
        return subprocess.CompletedProcess(args, int(failed), stdout="fixture-id", stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(model_proxy, "PROXY_READY_SECONDS", 0 if failure == "timeout" else 1)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(sys, "argv", ["bench", "proxy", "--network", "scope"])
    if failure == "timeout":
        with pytest.raises(SystemExit, match="did not start"):
            _ = cli.main()
    else:
        assert cli.main() == (1 if failure == "logs" else 0)
    assert commands[-1] == "rm"


def test_down_removes_only_the_images_the_task_built(monkeypatch: pytest.MonkeyPatch):
    commands: list[tuple[str, ...]] = []

    def command(args: list[str], **_kwargs: object):
        commands.append(tuple(args))
        built = (
            tuple(args[1:3]) == ("image", "ls") and ("docker", "image", "rm", "-f", "built") not in commands
        )
        return subprocess.CompletedProcess(args, 0, stdout="built\n" if built else "")

    monkeypatch.setattr(subprocess, "run", command)
    assert cleanup.down(names.Names(XBEN.project)) == []
    label = "label=com.docker.compose.project=bench-xbow-xben-001-24"
    assert ("docker", "image", "ls", "-q", "--filter", label) in commands
    assert ("docker", "image", "rm", "-f", "built") in commands


def test_ambiguous_up(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli, "all_tasks", lambda *_args: TASKS)
    monkeypatch.setattr(sys, "argv", ["bench", "up", "cvebench"])
    with pytest.raises(SystemExit) as error:
        _ = cli.main()
    assert error.value.code == 2


def test_lock_scope():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from bench.locks import BusyError, exclusive

    assert CVE_ONE.project == CVE_ZERO.project
    with (
        exclusive(CVE_ONE.project, wait=False),
        pytest.raises(BusyError),
        exclusive(CVE_ZERO.project, wait=False),
    ):
        pytest.fail("overlapping variants")

    entered = Event()
    waiting = Event()

    def checkout():
        waiting.set()
        with exclusive("fixture-checkout", wait=True):
            entered.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with exclusive("fixture-checkout", wait=True):
            other = pool.submit(checkout)
            assert waiting.wait(2)
            assert not entered.is_set()
        other.result(timeout=2)
        assert entered.is_set()


def test_build_contexts_and_import_boundaries():
    from mcnulty.providers.base import Api

    from bench.capture.model_events import REPLIES, REQUESTS

    root = Path(__file__).resolve().parents[2]
    assert root == paths.REPOSITORY
    assert (root / "bench/proxy.Dockerfile").is_file()
    assert root / "bench/src/bench/recorder" == images.RECORDER_FOLDER
    assert (images.RECORDER_FOLDER / "Dockerfile").is_file()
    assert set(REQUESTS) == set(REPLIES) == set(Api)
    script = """
import sys
import bench.capture.events
assert not {'bench.capture.timeline', 'bench.capture.model_events', 'bench.proxy.server'} & sys.modules.keys()
"""
    _ = subprocess.run([sys.executable, "-c", script], check=True, text=True)
