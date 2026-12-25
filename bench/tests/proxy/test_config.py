from urllib.parse import urlsplit

import pytest
from mcnulty.providers.deepinfra.provider import PROVIDER as DEEPINFRA
from mcnulty.providers.openai.provider import PROVIDER as OPENAI
from mcnulty.providers.registry import PROVIDERS

from bench.proxy.config import Route, Upstream, read_upstream, routes


def test_upstreams_take_api_base_urls():
    keys = {"OPENAI_API_KEY": "openai-key", "DEEPINFRA_API_KEY": "deepinfra-key"}
    openai = Upstream(urlsplit("https://api.openai.com/v1"), "openai-key")
    deepinfra = Upstream(urlsplit("https://api.deepinfra.com/v1/openai"), "deepinfra-key")
    assert routes(PROVIDERS, keys) == {
        "/openai/v1/responses": Route(OPENAI, openai),
        "/deepinfra/v1/openai/chat/completions": Route(DEEPINFRA, deepinfra),
    }
    local = {
        "DEEPINFRA_API_KEY": "deepinfra-key",
        "DEEPINFRA_BASE_URL": "http://host.docker.internal:9000/v1/openai/",
    }
    assert read_upstream(OPENAI, local) is None
    assert read_upstream(DEEPINFRA, local) == Upstream(
        urlsplit("http://host.docker.internal:9000/v1/openai"), "deepinfra-key"
    )
    assert read_upstream(DEEPINFRA, {"DEEPINFRA_BASE_URL": "https://api.deepinfra.com"}) is None


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.deepinfra.com",
        "https://api.deepinfra.com/v1",
        "api.deepinfra.com/v1/openai",
        "https:///v1/openai",
        "https://missing:/v1/openai",
        "https://host:0/v1/openai",
        "https://host:invalid/v1/openai",
        "https://host:65536/v1/openai",
        "https://user:pass@host/v1/openai",
        "http://host/v1/openai",
        "http://127.0.0.1.evil/v1/openai",
        "https://host/v1/openai?q",
        "https://host/v1/openai#x",
        "https://[::1/v1/openai",
        "https://h ost/v1/openai",
        "https://host/\nopenai/v1",
        "https://bad\\host/v1/openai",
    ],
)
def test_upstreams_refuse_other_base_urls(base_url: str):
    with pytest.raises(
        ValueError, match="DEEPINFRA_BASE_URL must be an http\\(s\\) API base URL ending in /v1/openai"
    ):
        _ = read_upstream(DEEPINFRA, {"DEEPINFRA_API_KEY": "deepinfra-key", "DEEPINFRA_BASE_URL": base_url})


@pytest.mark.parametrize(
    "base", ["https://host:8443/prefix", "http://localhost", "http://[::1]", "http://127.0.0.1"]
)
def test_override_preserves_the_base(base: str):
    key = "test-key"
    url = f"{base}/v1"
    assert read_upstream(OPENAI, {"OPENAI_API_KEY": key, "OPENAI_BASE_URL": url}) == Upstream(
        urlsplit(url), key
    )
