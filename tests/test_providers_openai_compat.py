"""OpenAI-compatible adapter tests — all traffic served by MockTransport.

Covers: non-streaming completion + tool_call parsing, SSE tool-call assembly
across chunks, malformed SSE, both /models response shapes, capability
reporting, HTTP/transport error mapping and key non-leakage.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas.contracts import ChatMessage, CompletionRequest, ProviderError
from atlas.providers.openai_compat import OpenAICompatibleProvider

from provider_test_support import (
    FAKE_KEY,
    MODELS_BARE_SHAPE,
    MODELS_DATA_SHAPE,
    OAI_COMPLETION,
    json_responder,
    oai_sse,
    openai_stream_events,
    routing_transport,
    sse_responder,
    text_responder,
)

BASE = "https://mock.test/v1"


def make_provider(
    transport: httpx.MockTransport, name: str = "mock"
) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        name=name, base_url=BASE, api_key=FAKE_KEY, transport=transport
    )


def simple_request(model: str = "mock/step-5-preview") -> CompletionRequest:
    return CompletionRequest(
        messages=[ChatMessage(role="user", content="hello")],
        model=model,
        provider="mock",
    )


def capture_handler(
    store: list[dict], payload: dict
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        store.append(json.loads(request.content))
        return httpx.Response(200, json=payload)

    return handler


# --------------------------------------------------------------- completion
async def test_complete_parses_text_tool_calls_and_usage() -> None:
    provider = make_provider(
        routing_transport([("chat/completions", json_responder(OAI_COMPLETION))])
    )
    result = await provider.complete(simple_request())

    assert result.content == "Hello from the mock."
    assert len(result.tool_calls) == 1
    call = result.tool_calls[0]
    assert (call.id, call.name) == ("call_abc", "fs.read")
    assert call.arguments == {"path": "README.md"}     # JSON string -> dict
    assert result.usage.input_tokens == 11
    assert result.usage.output_tokens == 7
    assert result.usage.reasoning_tokens == 3
    assert result.finish_reason == "tool_calls"
    assert result.provider == "mock"
    assert result.model == "mock/step-5-preview"


async def test_complete_strips_provider_prefix_from_model() -> None:
    seen: list[dict] = []
    provider = make_provider(
        routing_transport([("chat/completions", capture_handler(seen, OAI_COMPLETION))])
    )
    await provider.complete(simple_request("mock/step-5-preview"))
    assert seen[0]["model"] == "step-5-preview"


async def test_complete_posts_tools_and_reasoning_effort() -> None:
    seen: list[dict] = []
    provider = make_provider(
        routing_transport([("chat/completions", capture_handler(seen, OAI_COMPLETION))])
    )
    req = CompletionRequest(
        messages=[ChatMessage(role="user", content="hi")],
        model="mock/step-5-preview",
        provider="mock",
        tools=[{"type": "function", "function": {"name": "fs.read", "parameters": {}}}],
        reasoning_effort="high",
        max_tokens=64,
    )
    await provider.complete(req)
    body = seen[0]
    assert body["tools"][0]["function"]["name"] == "fs.read"
    assert body["tool_choice"] == "auto"
    assert body["reasoning_effort"] == "high"
    assert body["max_tokens"] == 64
    assert body["stream"] is False


async def test_complete_missing_choices_is_not_retryable() -> None:
    provider = make_provider(routing_transport([("chat/completions", json_responder({"id": "x"}))]))
    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(simple_request())
    assert excinfo.value.retryable is False


async def test_malformed_tool_arguments_in_response_raise() -> None:
    broken = {
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "c", "function": {"name": "f", "arguments": "{not json"}}
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }
    provider = make_provider(routing_transport([("chat/completions", json_responder(broken))]))
    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(simple_request())
    assert excinfo.value.retryable is False


# ------------------------------------------------------------------ streaming
async def test_stream_assembles_tool_call_across_chunks() -> None:
    provider = make_provider(
        routing_transport([("chat/completions", sse_responder(oai_sse(openai_stream_events())))])
    )
    chunks = [chunk async for chunk in provider.stream(simple_request())]

    tool_chunks = [c for c in chunks if c.kind == "tool_call"]
    assert tool_chunks, "expected tool_call chunks"
    final = tool_chunks[-1].tool_call
    assert (final.id, final.name) == ("call_abc", "fs.read")
    assert final.arguments == {"path": "README.md"}    # fragments concatenated

    usage_chunks = [c for c in chunks if c.kind == "usage"]
    assert usage_chunks and usage_chunks[0].usage.input_tokens == 12
    assert chunks[-1].kind == "done"
    assert chunks[-1].text == "tool_calls"
    assert all(c.provider == "mock" for c in chunks)
    assert all(c.model == "mock/step-5-preview" for c in chunks)


async def test_stream_yields_text_deltas() -> None:
    events = [
        '{"choices":[{"index":0,"delta":{"role":"assistant","content":"Hel"}}]}',
        '{"choices":[{"index":0,"delta":{"content":"lo"}}]}',
        '{"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}',
    ]
    provider = make_provider(
        routing_transport([("chat/completions", sse_responder(oai_sse(events)))])
    )
    text = "".join(
        [c.text async for c in provider.stream(simple_request()) if c.kind == "text"]
    )
    assert text == "Hello"


async def test_stream_malformed_sse_raises_provider_error() -> None:
    lines = oai_sse(['{"choices":[{"delta":{"content":"ok"}}]}', "{not json at all"])
    provider = make_provider(routing_transport([("chat/completions", sse_responder(lines))]))
    with pytest.raises(ProviderError) as excinfo:
        async for _ in provider.stream(simple_request()):
            pass
    assert excinfo.value.retryable is False


async def test_stream_truncated_tool_arguments_raise() -> None:
    events = [
        '{"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c1",'
        '"function":{"name":"fs.read","arguments":"{\\"path\\":"}}]}}]}',
    ]
    provider = make_provider(
        routing_transport([("chat/completions", sse_responder(oai_sse(events)))])
    )
    with pytest.raises(ProviderError) as excinfo:
        async for _ in provider.stream(simple_request()):
            pass
    assert "arguments" in str(excinfo.value)


async def test_stream_in_stream_error_event_is_mapped() -> None:
    events = ['{"error":{"message":"rate limited","code":429,"type":"rate_limit_error"}}']
    provider = make_provider(
        routing_transport([("chat/completions", sse_responder(oai_sse(events)))])
    )
    with pytest.raises(ProviderError) as excinfo:
        async for _ in provider.stream(simple_request()):
            pass
    assert excinfo.value.retryable is True


async def test_stream_http_error_before_body() -> None:
    provider = make_provider(
        routing_transport([("chat/completions", json_responder({"error": "nope"}, status=500))])
    )
    with pytest.raises(ProviderError) as excinfo:
        async for _ in provider.stream(simple_request()):
            pass
    assert excinfo.value.retryable is True


# ------------------------------------------------------------------ discovery
async def test_discover_parses_data_shape() -> None:
    provider = make_provider(routing_transport([("/models", json_responder(MODELS_DATA_SHAPE))]))
    models = await provider.discover_models()
    assert [m.id for m in models] == [
        "mock/step-5-preview",
        "mock/meta/mystery-model-1",
    ]
    assert all(m.provider == "mock" for m in models)

    first = models[0]
    assert first.context_length == 1000000
    assert first.display_name == "step-5-preview"

    second = models[1]
    assert second.context_length is None      # missing field stays unknown
    assert second.modalities == ["text"]
    assert second.supports_tools is False     # no flags, no matching hint


async def test_discover_parses_bare_list_shape() -> None:
    provider = make_provider(
        routing_transport([("/models", json_responder(MODELS_BARE_SHAPE))])
    )
    models = await provider.discover_models()
    assert [m.id for m in models] == [
        "mock/step-5-preview",
        "mock/meta/mystery-model-1",
    ]
    assert models[0].context_length == 1000000
    assert models[0].display_name == "Step 5 Preview"    # name field honoured


async def test_discover_empty_list_returns_empty() -> None:
    provider = make_provider(routing_transport([("/models", json_responder({"data": []}))]))
    assert await provider.discover_models() == []


async def test_discover_non_json_is_provider_error() -> None:
    provider = make_provider(routing_transport([("/models", text_responder("<html>nope</html>"))]))
    with pytest.raises(ProviderError):
        await provider.discover_models()


# --------------------------------------------------------------- capabilities
async def test_supports_reports_discovered_metadata() -> None:
    payload = {
        "data": [
            {
                "id": "vision-model",
                "supports_tools": True,
                "supports_vision": True,
                "reasoning": True,
            }
        ]
    }
    provider = make_provider(routing_transport([("/models", json_responder(payload))]))
    await provider.discover_models()
    assert provider.supports("tools", "vision-model") is True
    assert provider.supports("vision") is True
    assert provider.supports("reasoning") is True
    assert provider.supports("audio") is False            # unknown capability


async def test_supports_falls_back_to_id_hints() -> None:
    payload = {"data": [{"id": "qwen3-vl-235b-thinking"}]}
    provider = make_provider(routing_transport([("/models", json_responder(payload))]))
    models = await provider.discover_models()
    assert models[0].supports_vision is True
    assert models[0].supports_reasoning is True
    assert provider.supports("vision") is True


async def test_supports_is_honest_without_metadata() -> None:
    provider = make_provider(httpx.MockTransport(lambda request: httpx.Response(200)), name="weird")
    assert provider.supports("tools") is False
    assert provider.supports("reasoning") is False


# -------------------------------------------------------------------- errors
@pytest.mark.parametrize(
    "status,expected",
    [(429, True), (500, True), (503, True), (408, True), (401, False), (403, False), (400, False)],
)
async def test_http_status_maps_to_retryability(status: int, expected: bool) -> None:
    provider = make_provider(
        routing_transport([("chat/completions", json_responder({"error": "x"}, status=status))])
    )
    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(simple_request())
    assert excinfo.value.retryable is expected


async def test_timeout_is_retryable() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated timeout")

    provider = make_provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(simple_request())
    assert excinfo.value.retryable is True
    assert "timeout" in str(excinfo.value)


async def test_connection_error_is_retryable() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("simulated connection failure")

    provider = make_provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(simple_request())
    assert excinfo.value.retryable is True


async def test_key_value_never_leaks_into_errors() -> None:
    # The 401 body deliberately echoes the credential; it must not survive.
    body = {"error": {"message": f"invalid api key {FAKE_KEY}", "code": 401}}
    provider = make_provider(
        routing_transport([("chat/completions", json_responder(body, status=401))])
    )
    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(simple_request())
    assert FAKE_KEY not in str(excinfo.value)
    assert FAKE_KEY not in repr(excinfo.value)


async def test_key_is_sent_as_bearer_header() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization", ""))
        return httpx.Response(200, json=OAI_COMPLETION)

    provider = make_provider(routing_transport([("chat/completions", handler)]))
    await provider.complete(simple_request())
    assert seen == [f"Bearer {FAKE_KEY}"]


# -------------------------------------------------------------------- health
async def test_health_check_reports_model_count() -> None:
    provider = make_provider(routing_transport([("/models", json_responder(MODELS_DATA_SHAPE))]))
    status = await provider.health_check()
    assert status.status == "healthy"
    assert status.provider == "mock"
    assert "2 models" in status.detail
    assert status.latency_ms is not None


async def test_health_check_falls_back_to_completion_probe() -> None:
    routes = [("/models", json_responder({"error": "no models endpoint"}, status=404))]

    def completion_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=OAI_COMPLETION)

    provider = make_provider(
        routing_transport(routes + [("chat/completions", completion_handler)])
    )
    status = await provider.health_check(model_id="mock/step-5-preview")
    assert status.status == "healthy"
    assert "probe" in status.detail


async def test_health_check_down_when_everything_fails() -> None:
    provider = make_provider(
        routing_transport(
            [
                ("/models", json_responder({"error": "boom"}, status=500)),
                ("chat/completions", json_responder({"error": "boom"}, status=500)),
            ]
        )
    )
    with pytest.raises(ProviderError) as excinfo:
        await provider.health_check()
    assert excinfo.value.retryable is True


# ---------------------------------------------------- assistant message wire
async def test_assistant_tool_calls_become_wire_tool_calls() -> None:
    seen: list[dict] = []
    provider = make_provider(
        routing_transport([("chat/completions", capture_handler(seen, OAI_COMPLETION))])
    )
    req = CompletionRequest(
        messages=[
            ChatMessage(role="system", content="be terse"),
            ChatMessage(role="user", content="read a file"),
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=[{"id": "c1", "name": "fs.read", "arguments": {"path": "a.txt"}}],
            ),
            ChatMessage(role="tool", content="file body", tool_call_id="c1", name="fs.read"),
        ],
        model="mock/step-5-preview",
        provider="mock",
    )
    await provider.complete(req)
    messages = seen[0]["messages"]
    assert messages[0]["role"] == "system"
    assert messages[1]["role"] == "user"
    assert messages[2]["tool_calls"][0]["id"] == "c1"
    assert messages[2]["tool_calls"][0]["function"]["name"] == "fs.read"
    assert messages[2]["tool_calls"][0]["function"]["arguments"] == '{"path": "a.txt"}'
    assert messages[3]["role"] == "tool"
    assert messages[3]["tool_call_id"] == "c1"
    assert messages[3]["content"] == "file body"


async def test_content_parts_pass_through() -> None:
    seen: list[dict] = []
    provider = make_provider(
        routing_transport([("chat/completions", capture_handler(seen, OAI_COMPLETION))])
    )
    req = CompletionRequest(
        messages=[
            ChatMessage(
                role="user",
                content=[
                    {"type": "text", "text": "what is this?"},
                    {"type": "image_url", "image_url": {"url": "https://x.test/i.png"}},
                ],
            )
        ],
        model="mock/step-5-preview",
        provider="mock",
    )
    await provider.complete(req)
    parts = seen[0]["messages"][0]["content"]
    assert parts[0]["type"] == "text"
    assert parts[1]["type"] == "image_url"


async def test_base_url_joining_without_trailing_slash() -> None:
    from atlas.providers.base import join_url

    assert join_url("https://x.test/v1", "chat/completions") == "https://x.test/v1/chat/completions"
    assert join_url("https://x.test/v1/", "chat/completions") == "https://x.test/v1/chat/completions"
    assert join_url("https://x.test", "v1/messages") == "https://x.test/v1/messages"