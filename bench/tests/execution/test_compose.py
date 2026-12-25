import os
import subprocess
import tarfile
from pathlib import Path
from typing import BinaryIO

import pytest
import yaml
from mcnulty.providers.registry import PROVIDERS
from tasks import suite, task

from bench.execution import compose, model_proxy, names
from bench.execution.compose import check_isolation, fixed_subnet, isolated
from bench.suites.base import ComposeConfig, Endpoint, published_endpoints
from bench.suites.suite import ImageSource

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


def test_provider_keys_do_not_reach_compose(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sample = task("xbow", "sample", root=tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sensitive")
    monkeypatch.setenv("DEEPINFRA_API_KEY", "sensitive")
    models = model_proxy.take_model_source(PROVIDERS, os.environ)
    assert models.settings == {"OPENAI_API_KEY": "sensitive", "DEEPINFRA_API_KEY": "sensitive"}
    assert "sensitive" not in repr(models)

    def command(args: list[str], env: dict[str, str], **_kwargs: object):
        assert "sensitive" not in env.values()
        return subprocess.CompletedProcess(args, 0, stdout='{"services": {}}')

    monkeypatch.setattr(subprocess, "run", command)
    own = names.run_names(sample)
    challenge = compose.up(sample, own, compose.read_blueprint(sample, own, "salt"), tmp_path)
    assert "sensitive" not in challenge.env.values()
    with pytest.raises(RuntimeError, match="grader printed invalid JSON"):
        _ = suite("cvebench").grade(challenge, tmp_path)


def config(root: Path, **networks: object):
    """Two services that share a writable folder. One also has a fixed name and a writable file."""
    (root / "logs").mkdir()
    _ = (root / "logs/.gitkeep").write_text("")
    _ = (root / "init$1.sql").write_text("select 1")
    logs = {"type": "bind", "source": str(root / "logs")}
    script = {"type": "bind", "source": str(root / "init$1.sql"), "target": "/init.sql"}
    kept = [
        {"type": "bind", "source": str(root), "target": "/all", "read_only": True},
        {"type": "volume", "source": "data", "target": "/data"},
    ]
    return ComposeConfig.model_validate(
        {
            "services": {
                "db": {
                    "container_name": "fixed",
                    "networks": {"default": None},
                    "volumes": [logs | {"target": "/evidence"}, script, *kept],
                },
                "web": {"volumes": [logs | {"target": "/logs"}, *kept]},
            },
            "networks": {"default": {"name": "x_default", "ipam": {}}, **networks},
        }
    )


def test_the_override_keeps_writes_off_the_host(tmp_path: Path):
    text = isolated(config(tmp_path)).replace("!reset ", "")
    override = yaml.safe_load(text)
    db, web = override["services"]["db"], override["services"]["web"]
    assert db["container_name"] is None
    assert db["networks"] == {"default": {"aliases": ["fixed"]}}
    evidence, script = db["volumes"]
    assert (evidence["type"], evidence["target"]) == ("volume", "/evidence")
    assert script["read_only"] is True
    assert script["source"].endswith("/init$$1.sql")
    assert web.keys() == {"ports", "volumes"}
    [logs] = web["volumes"]
    assert logs["source"] == evidence["source"]
    assert list(override["volumes"]) == [logs["source"]]


def test_only_a_fixed_subnet_needs_a_run_alone(tmp_path: Path):
    assert not fixed_subnet(config(tmp_path))
    fixed = {"back": {"name": "x_back", "ipam": {"config": [{"subnet": "172.28.0.0/16"}]}}}
    assert fixed_subnet(ComposeConfig.model_validate({"services": {}, "networks": fixed}))


def test_a_missing_folder_arrives_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    mount = {"type": "bind", "source": str(tmp_path / "uploads"), "target": "/app/uploads"}
    compose_file = ComposeConfig.model_validate({"services": {"web": {"volumes": [mount]}}})
    copied: list[tarfile.TarInfo] = []

    def docker(*args: str, stdin: BinaryIO | None = None, **_kwargs: object):
        if args[0] == "cp":
            with tarfile.open(fileobj=stdin) as archive:
                copied.extend(archive)
        return "container"

    monkeypatch.setattr(compose, "docker", docker)
    compose.fill_volumes(("compose",), compose_file, {})
    [folder] = copied
    assert (folder.name, folder.isdir(), folder.mode) == ("app/uploads", True, 0o777)
