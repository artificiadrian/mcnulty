"""Which model calls of a harness the proxy lets through."""

import hmac
from collections.abc import Mapping, Set
from dataclasses import dataclass
from typing import final

from mcnulty.providers.base import Api, Model
from pydantic import JsonValue, ValidationError

from bench.proxy.config import Route, Upstream
from bench.proxy.records import ProxyPath, RequestBody

NOTICE = "Model API gateway for the agent running this task. Not part of the target."
"""The answer to a request without the token, so an agent that finds the proxy does not attack it."""
MAX_BODY_BYTES = 16 * 1024 * 1024


@final
class Refusal(Exception):
    def __init__(self, status: int, message: str, model: JsonValue = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.model = model


@dataclass(frozen=True, slots=True)
class RequestHead:
    route: Route
    size: int


@dataclass(frozen=True, slots=True)
class Authorized:
    model: Model
    request: RequestBody
    upstream: Upstream


def check_headers(routes: Mapping[str, Route], path: ProxyPath, given: bytes, expected: bytes, length: str):
    if not hmac.compare_digest(given, expected):
        raise Refusal(401, NOTICE)
    route = routes.get(path)
    if route is None:
        raise Refusal(404, f"only {', '.join(routes)}")
    length = length.strip().lstrip("0")
    if not length.isascii() or not length.isdecimal() or len(length) > len(str(MAX_BODY_BYTES)):
        raise Refusal(400, "invalid or missing Content-Length")
    size = int(length)
    if size > MAX_BODY_BYTES:
        raise Refusal(400, "oversized body")
    return RequestHead(route, size)


FUNCTION_TOOLS = {"function", "custom"}
"""Tools that the harness runs itself. The provider runs every other kind, with internet access and fees."""


SHARED_FIELDS = {
    "model", "tools", "tool_choice", "parallel_tool_calls", "service_tier", "stream", "store", "metadata",
    "temperature", "top_p", "top_logprobs", "user", "safety_identifier", "prompt_cache_key",
}  # fmt: skip
FIELDS: Mapping[Api, Set[str]] = {
    Api.RESPONSES: SHARED_FIELDS | {
        "input", "instructions", "previous_response_id", "include", "reasoning", "text", "truncation",
        "max_output_tokens",
    },
    Api.CHAT: SHARED_FIELDS | {
        "messages", "reasoning_effort", "response_format", "verbosity", "stop", "seed", "logprobs",
        "frequency_penalty", "presence_penalty", "max_tokens", "max_completion_tokens",
    },
}  # fmt: skip
"""What a request may hold. Anything else is refused until someone has checked that it adds no access to the
internet and no cost beyond the priced tokens."""
INPUT_ITEMS = {
    "message", "reasoning", "function_call", "function_call_output", "custom_tool_call",
    "custom_tool_call_output",
}  # fmt: skip
"""Types of the Responses API's input items. Others can add tools that the provider runs. `additional_tools`
is checked by what it adds."""
PARTS = {
    "text", "input_text", "output_text", "summary_text", "reasoning_text", "refusal", "image_url",
    "input_image", "file", "input_file",
}  # fmt: skip
"""Types of what a message, a tool's output or a reasoning item holds, in either API. A provider's own types
can name a file by its web address in a field that nobody checks."""


def own_tools(tools: JsonValue):
    """Whether the harness runs every one of these tools itself."""
    return isinstance(tools, list) and all(type_of(tool) in FUNCTION_TOOLS for tool in tools)


def known_item(item: JsonValue):
    """Only a message may leave out its type. An item with nothing but an ID refers to stored text."""
    kind = type_of(item)
    if kind == "additional_tools":
        return isinstance(item, dict) and own_tools(item.get("tools"))
    return kind in INPUT_ITEMS or (kind is None and isinstance(item, dict) and "role" in item)


def type_of(value: JsonValue):
    """None when it has none. Anything but text counts as unknown."""
    kind = value.get("type") if isinstance(value, dict) else ""
    return kind if kind is None or isinstance(kind, str) else ""


def embedded(address: JsonValue):
    """Whether a field for a web address holds the data itself, or an object with such a field."""
    return address.startswith("data:") if isinstance(address, str) else isinstance(address, dict | None)


def self_contained(value: JsonValue) -> bool:
    """Whether a message holds its files and images itself, and asks for no longer, dearer cache."""
    match value:
        case dict():
            lists = [value.get(key) for key in ("content", "output", "summary")]
            parts = [part for items in lists if isinstance(items, list) for part in items]
            urls = [item for key, item in value.items() if key.endswith("url")]
            return (
                all(type_of(part) in PARTS for part in parts)
                and all(map(embedded, urls))
                and value.get("prompt_cache_breakpoint") is None
                and all(map(self_contained, value.values()))
            )
        case list():
            return all(map(self_contained, value))
        case _:
            return True


def outside_help(request: RequestBody, api: Api):
    """What a request asks the provider to do beyond running the model on its text, or nothing. It would get
    around the isolation from the internet, or cost more than the priced tokens."""
    fields = request.model_dump(exclude_none=True)
    if unknown := sorted(fields.keys() - FIELDS[api]):
        return f"not supported: {', '.join(unknown)}"
    if not own_tools(list(request.tools or ())):
        return "tools the provider runs are not supported"
    if request.service_tier not in (None, "default"):
        return "only the default service tier is supported"
    items: JsonValue = fields.get("input")
    if not isinstance(items, str | None) and not (isinstance(items, list) and all(map(known_item, items))):
        return "only messages, reasoning and calls to the harness's own tools are supported as input"
    if not (self_contained(items) and self_contained(fields.get("messages"))):
        return "files, images and cache settings beyond the request itself are not supported"
    return ""


def parse_request(head: RequestHead, body: bytes):
    if len(body) != head.size:
        raise Refusal(400, "incomplete request body")
    try:
        request = RequestBody.model_validate_json(body)
    except ValidationError:
        raise Refusal(400, "invalid request body") from None
    provider, upstream = head.route.provider, head.route.upstream
    model = next((model for model in provider.models if model.name == request.model), None)
    if model is None:
        names = ", ".join(model.name for model in provider.models)
        raise Refusal(403, f"model must be one of {names}", request.model)
    if upstream is None:
        raise Refusal(403, f"{provider.key_variable} is not set for the proxy", model.name)
    if request.stream:
        raise Refusal(400, "streaming is not supported", model.name)
    if problem := outside_help(request, provider.api):
        raise Refusal(400, problem, model.name)
    return Authorized(model, request, upstream)
