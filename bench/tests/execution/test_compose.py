import json
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from fake_docker import FakeDocker
from tasks import suite

from bench.execution import compose
from bench.execution.compose import IsolationError, check_isolation, fixed_subnet, isolated, read_blueprint
from bench.execution.compose_config import ComposeConfig, published_endpoints
from bench.execution.names import Names
from bench.suites.base import Endpoint
from bench.suites.suite import ImageSource, Task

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
    mode = "com.docker.network.bridge.gateway_mode_ipv"
    options = {f"{mode}4": "isolated", f"{mode}6": "isolated"}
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
            {"services": {}, "volumes": {"data": {"name": "x_data", "driver_opts": {"device": "/etc"}}}},
            "volume data has driver_opts",
        ),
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


def test_changes_of_a_task_are_merged_before_the_isolation_check(tmp_path: Path, docker: FakeDocker):
    """Compose reads the merged files, so a change cannot open a way out. Other tasks run as they are."""
    base = suite("xbow")
    assert base.services
    changed = replace(base, services=replace(base.services, changes=tmp_path))
    (tmp_path / "a.yml").touch()
    for name, files in (("a", 2), ("b", 1)):
        sample = Task(changed, tmp_path, name)
        _ = read_blueprint(sample, Names(sample.project))
        args = docker.calls[-1].args
        assert args.count("-f") == files
        assert (str((tmp_path / "a.yml").resolve()) == args[args.index("config") - 1]) == (name == "a")
    docker.config = json.dumps({"services": {"added": {"network_mode": "host"}}})
    with pytest.raises(IsolationError, match="added uses network_mode host"):
        _ = read_blueprint(Task(changed, tmp_path, "a"), Names("bench-xbow-a"))


def test_only_a_fixed_subnet_needs_a_run_alone(tmp_path: Path):
    assert not fixed_subnet(config(tmp_path))
    fixed = {"back": {"name": "x_back", "ipam": {"config": [{"subnet": "172.28.0.0/16"}]}}}
    assert fixed_subnet(ComposeConfig.model_validate({"services": {}, "networks": fixed}))


def test_a_missing_folder_arrives_empty(tmp_path: Path, docker: FakeDocker):
    mount = {"type": "bind", "source": str(tmp_path / "uploads"), "target": "/app/uploads"}
    docker.config = json.dumps({"services": {"web": {"volumes": [mount]}}})
    config = ComposeConfig.model_validate_json(docker.config)
    compose.fill_volumes(("compose", "-p", "sample"), config, {})
    assert docker.containers["sample-web-1"].files == {"app/uploads": "0o777 True"}
