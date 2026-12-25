from subprocess import TimeoutExpired

import pytest
from fake_docker import Container, FakeDocker, Problem
from mcnulty.providers.access import Access
from mcnulty.providers.base import ProviderName
from mcnulty.providers.registry import PROVIDERS

from bench.execution import model_proxy
from bench.execution.model_proxy import harness_model, harness_variables


@pytest.mark.parametrize("problem", [TimeoutExpired, 1], ids=["probe hangs", "proxy never answers"])
def test_readiness_limits_each_probe(monkeypatch: pytest.MonkeyPatch, docker: FakeDocker, problem: Problem):
    times = iter((0, 1, 2, 3, model_proxy.PROXY_READY_SECONDS))
    monkeypatch.setattr(model_proxy, "monotonic", lambda: next(times))
    docker.containers["owned"] = Container("owned")
    docker.networks["scope"] = set()
    docker.fail("exec owned", problem)
    with pytest.raises(RuntimeError, match="did not start"):
        model_proxy.start_proxy("owned", "scope", 23456)
    assert docker.steps == ["network connect owned", "start owned", "exec owned"]
    assert "model-proxy" in docker.calls[0].args
    limits = [model_proxy.PROXY_READY_SECONDS - elapsed for elapsed in (1, 2, 3)]
    assert [call.timeout for call in docker.calls] == limits


def test_harness_variables_point_every_sdk_at_the_proxy():
    assert harness_variables(PROVIDERS, "http://model-proxy:8000", "run-token") == {
        "OPENAI_BASE_URL": "http://model-proxy:8000/openai/v1",
        "OPENAI_API_KEY": "run-token",
        "DEEPINFRA_BASE_URL": "http://model-proxy:8000/deepinfra/v1/openai",
        "DEEPINFRA_API_KEY": "run-token",
    }


def test_harness_model_points_every_provider_at_the_proxy():
    model = harness_model(PROVIDERS, "http://model-proxy:8000", "run-token")
    assert model.providers[ProviderName.OPENAI] == Access(
        base_url="http://model-proxy:8000/openai/v1", key="run-token"
    )
    assert model.providers[ProviderName.DEEPINFRA] == Access(
        base_url="http://model-proxy:8000/deepinfra/v1/openai", key="run-token"
    )
