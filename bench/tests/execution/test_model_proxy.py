from mcnulty.providers.access import Access
from mcnulty.providers.base import ProviderName
from mcnulty.providers.registry import PROVIDERS

from bench.execution.model_proxy import harness_model, harness_variables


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
