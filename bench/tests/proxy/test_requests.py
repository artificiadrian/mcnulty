"""Which requests the proxy lets through. `test_proxy` checks what a refusal looks like to a client."""

import json
from typing import Any

import pytest
from mcnulty.providers.registry import PROVIDERS

from bench.proxy.config import routes
from bench.proxy.records import ProxyPath
from bench.proxy.requests import Refusal, RequestHead, parse_request

RESPONSES = "/openai/v1/responses"
CHAT = "/deepinfra/v1/openai/chat/completions"
ROUTES = routes(PROVIDERS, {"OPENAI_API_KEY": "openai-key", "DEEPINFRA_API_KEY": "deepinfra-key"})


def parse(body: dict[str, Any], path: str = RESPONSES, model: str = "gpt-6-luna"):
    data = json.dumps({"model": model, **body}).encode()
    return parse_request(RequestHead(ROUTES[ProxyPath(path)], len(data)), data)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"tools": [{"type": "function"}, {"type": "web_search"}]}, "tools the provider runs"),
        ({"tools": [{"type": "mcp", "server_url": "https://example.com"}]}, "tools the provider runs"),
        ({"tools": ["web_search"]}, "tools the provider runs"),
        ({"web_search_options": {}}, "web_search_options"),
        ({"prompt": {"id": "stored"}}, "prompt"),
        ({"conversation": "stored"}, "conversation"),
        ({"n": 2}, "n"),
        ({"models": ["dearer/model"]}, "models"),
        ({"prompt_cache_options": {"ttl": "12h"}}, "prompt_cache_options"),
        ({"max_tokens": 1}, "max_tokens"),
        ({"service_tier": "priority"}, "service tier"),
        ({"service_tier": "auto"}, "service tier"),
        ({"background": True}, "background"),
        ({"input": [{"type": "additional_tools", "tools": [{"type": "web_search"}]}]}, "as input"),
        ({"input": [{"type": "additional_tools"}]}, "as input"),
        (
            {"input": [{"type": "additional_tools", "tools": [{"type": "function"}, {"type": "mcp"}]}]},
            "as input",
        ),
        ({"input": [{"type": "configuration_update"}]}, "as input"),
        ({"input": [{"type": ["message"]}]}, "as input"),
        ({"input": [{"id": "msg_1"}]}, "as input"),
        ({"input": {"role": "user", "content": "hello"}}, "as input"),
        (
            {
                "input": [
                    {"role": "user", "content": [{"type": "input_file", "file_url": "https://example.com"}]}
                ]
            },
            "files",
        ),
        (
            {
                "input": [
                    {"role": "user", "content": [{"type": "input_image", "image_url": " //example.com"}]}
                ]
            },
            "files",
        ),
        (
            {
                "input": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": "a", "prompt_cache_breakpoint": {"ttl": "12h"}}
                        ],
                    }
                ]
            },
            "cache",
        ),
        ({"max_output_tokens": -5}, "invalid"),
        ({"max_output_tokens": True}, "invalid"),
    ],
)
def test_requests_that_escape_the_isolation_or_the_budget_are_refused(body: dict[str, Any], message: str):
    with pytest.raises(Refusal, match=message) as refusal:
        _ = parse(body)
    assert refusal.value.status == 400


@pytest.mark.parametrize(
    "part",
    [
        {"type": "video_url", "video_url": "https://example.com"},
        {"type": "audio_url", "audio_url": "https://example.com"},
        {"type": "video", "video": "https://example.com"},
        {"type": "image_url", "image_url": ["https://example.com"]},
        {"type": "image_url", "image_url": {"url": "//example.com"}},
        {"image": "https://example.com"},
    ],
)
def test_chat_messages_hold_their_media_themselves(part: dict[str, Any]):
    """A provider can take an address as plain text too, and fetch it."""
    messages = [{"role": "user", "content": [part]}]
    with pytest.raises(Refusal, match="files"):
        _ = parse({"messages": messages}, CHAT, "Qwen/Qwen4-35B-A3B")


def test_a_harness_may_use_its_own_tools_and_send_images():
    image = {"type": "input_image", "image_url": "data:image/png;base64,AA=="}
    text = {"type": "input_text", "text": "see https://example.com"}
    tools = [{"type": "function", "name": "run"}, {"type": "custom", "name": "shell"}]
    message = [{"role": "user", "content": [image, text]}]
    assert parse({"tools": tools, "service_tier": "default", "input": message}).model.name == "gpt-6-luna"
    chat = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": image["image_url"]}}]}]
    assert parse({"messages": chat}, CHAT, "Qwen/Qwen4-35B-A3B").model.name == "Qwen/Qwen4-35B-A3B"


def test_a_harness_may_send_a_reply_back():
    parts = [{"type": "output_text", "text": "see https://example.com"}, {"type": "refusal", "refusal": "no"}]
    items = [
        {"type": "reasoning", "id": "r", "summary": [{"type": "summary_text", "text": "a"}], "content": None},
        {"type": "message", "role": "assistant", "content": parts},
        {
            "type": "function_call",
            "call_id": "c",
            "name": "run",
            "arguments": '{"url": "https://example.com"}',
        },
        {"type": "function_call_output", "call_id": "c", "output": [{"type": "input_text", "text": "a"}]},
    ]
    assert parse({"input": items}).model.name == "gpt-6-luna"


def test_a_harness_may_add_its_own_tool_later():
    added = {
        "type": "additional_tools",
        "role": "developer",
        "tools": [{"type": "function", "name": "compact"}],
    }
    assert parse({"input": [added]}).model.name == "gpt-6-luna"
