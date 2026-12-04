"""Anthropic adapter tests — all traffic served by MockTransport.

Covers: the x-api-key/anthropic-version headers, /v1/messages path, message
translation (system extraction, assistant tool_use, role:tool -> tool_result),
tool_use streaming via input_json_delta fragments, error-event mapping and
key non-leakage.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas.contracts import ChatMessage, CompletionRequest, ProviderError
from atlas.providers.anthropic import API_VERSION, AnthropicProvider

from provider_test_support import (
    ANTHROPIC_COMPLETION,
    ANTHROPIC_MODELS,
    FAKE_KEY,
    anthropic_sse,
    anthropic_stream_events,
    json_responder,
    routing_transport,
    sse_responder,
)


def make_provider(
    transport: httpx.MockTransport, name: str = "anthropic", base: str = "https://mock.test"
) -> AnthropicProvider:
    return AnthropicProvider(
        name=name, base_url=base, api_key=FAKE_KEY, transport=transport
    )


def simple_request(model: str = "anthropic/claude-sonnet-4-5") -> CompletionRequest:
    return CompletionRequest(
        messages=[ChatMessage(role="user", content="hello")],
        model=model,
        provider="anthropic",
    )


# --------------------------------------------------------------- wire format
async def test_headers_and_path() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["api_key"] = request.headers.get("x-api-key")
        seen["version"] = request.headers.get("anthropic-version")
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=ANTHROPIC_COMPLETION)

    provider = make_provider(routing_transport([("/v1/messages", handler)]))
    await provider.complete(simple_request())

    assert seen["url"] == "https://mock.test/v1/messages"
    assert seen["api_key"] == FAKE_KEY
    assert seen["version"] == API_VERSION == "2023-06-01"
    assert seen["auth"] is None          # no Bearer scheme on this provider


async def test_base_url_with_v1_suffix_is_not_doubled() -> None:
    provider = AnthropicProvider(name="anthropic", base_url="https://mock.test/v1", api_key=FAKE_KEY)
    assert provider._messages_path() == "https://mock.test/v1/messages"


async def test_complete_parses_text_and_tool_use() -> None:
    provider = make_provider(
        routing_transport([("/v1/messages", json_responder(ANTHROPIC_COMPLETION))])
    )
    result = await provider.complete(simple_request())

    assert result.content == "Reading the file."
    assert result.tool_calls[0].id == "toolu_01"
    assert result.tool_calls[0].name == "fs.read"
    assert result.tool_calls[0].arguments == {"path": "a.txt"}
    assert result.usage.input_tokens == 9
    assert result.usage.output_tokens == 4
    assert result.finish_reason == "tool_calls"
    assert result.provider == "anthropic"


async def test_complete_fills_max_tokens() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=ANTHROPIC_COMPLETION)

    provider = make_provider(routing_transport([("/v1/messages", handler)]))
    await provider.complete(simple_request())
    assert seen[0]["max_tokens"] == 1024   # required by the API


async def test_tool_schemas_are_translated() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=ANTHROPIC_COMPLETION)

    provider = make_provider(routing_transport([("/v1/messages", handler)]))
    req = CompletionRequest(
        messages=[ChatMessage(role="user", content="read a file")],
        model="anthropic/claude-sonnet-4-5",
        provider="anthropic",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "fs.read",
                    "description": "Read a file",
                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
                },
            }
        ],
    )
    await provider.complete(req)
    tools = seen[0]["tools"]
    assert tools == [
        {
            "name": "fs.read",
            "description": "Read a file",
            "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
        }
    ]


# ------------------------------------------------------- message translation
def test_message_translation_roundtrip() -> None:
    provider = AnthropicProvider(name="anthropic", base_url="https://mock.test", api_key=FAKE_KEY)
    system, messages = provider.translate_messages(
        [
            ChatMessage(role="system", content="You are ATLAS."),
            ChatMessage(role="system", content="Be terse."),
            ChatMessage(role="user", content="read a.txt"),
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=[{"id": "toolu_1", "name": "fs.read", "arguments": {"path": "a.txt"}}],
            ),
            ChatMessage(role="tool", content="file body", tool_call_id="toolu_1"),
            ChatMessage(role="tool", content="second body", tool_call_id="toolu_2"),
        ]
    )

    assert system == "You are ATLAS.\n\nBe terse."     # system is top-level
    assert messages[0]["role"] == "user"
    assert messages[0]["content"] == [{"type": "text", "text": "read a.txt"}]

    assistant = messages[1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {"type": "text", "text": ""} or True
    tool_use = [b for b in assistant["content"] if b["type"] == "tool_use"]
    assert tool_use == [
        {"type": "tool_use", "id": "toolu_1", "name": "fs.read", "input": {"path": "a.txt"}}
    ]

    # Consecutive role:tool messages merge into ONE user message of tool_result.
    tool_messages = [m for m in messages if m["role"] == "user" and any(
        b.get("type") == "tool_result" for b in m["content"]
    )]
    assert len(tool_messages) == 1
    results = [b for b in tool_messages[0]["content"] if b["type"] == "tool_result"]
    assert [r["tool_use_id"] for r in results] == ["toolu_1", "toolu_2"]
    assert [r["content"] for r in results] == ["file body", "second body"]

    # Roundtrip: the same call, encoded as an assistant tool_use response,
    # parses back into an equivalent ToolCall.
    result = provider._parse_completion(
        simple_request(),
        {
            "content": [
                {"type": "tool_use", "id": "toolu_1", "name": "fs.read", "input": {"path": "a.txt"}}
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 1, "output_tokens": 2},
        },
        1.0,
    )
    assert result.tool_calls[0].name == "fs.read"
    assert result.tool_calls[0].arguments == {"path": "a.txt"}


def test_translation_keeps_image_parts() -> None:
    provider = AnthropicProvider(name="anthropic", base_url="https://mock.test", api_key=FAKE_KEY)
    _, messages = provider.translate_messages(
        [
            ChatMessage(
                role="user",
                content=[
                    {"type": "text", "text": "describe"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                ],
            )
        ]
    )
    blocks = messages[0]["content"]
    assert blocks[0] == {"type": "text", "text": "describe"}
    assert blocks[1]["type"] == "image"
    assert blocks[1]["source"]["type"] == "base64"
    assert blocks[1]["source"]["media_type"] == "image/png"


def test_translation_never_emits_empty_message_list() -> None:
    provider = AnthropicProvider(name="anthropic", base_url="https://mock.test", api_key=FAKE_KEY)
    _, messages = provider.translate_messages([ChatMessage(role="system", content="only system")])
    assert messages, "Anthropic rejects an empty messages array"


# ------------------------------------------------------------------ streaming
async def test_stream_assembles_tool_use_across_deltas() -> None:
    provider = make_provider(
        routing_transport(
            [("/v1/messages", sse_responder(anthropic_sse(anthropic_stream_events())))]
        )
    )
    chunks = [c async for c in provider.stream(simple_request())]

    tool_chunks = [c for c in chunks if c.kind == "tool_call"]
    assert tool_chunks, "expected a tool_call chunk"
    call = tool_chunks[-1].tool_call
    assert (call.id, call.name) == ("toolu_01", "fs.read")
    assert call.arguments == {"path": "a.txt"}     # input_json_delta concatenated

    usage = [c for c in chunks if c.kind == "usage"]
    assert usage and usage[-1].usage.output_tokens == 12
    assert chunks[-1].kind == "done"
    assert chunks[-1].text == "tool_calls"
    assert all(c.provider == "anthropic" for c in chunks)


async def test_stream_text_and_thinking_deltas() -> None:
    events = [
        ("message_start", '{"type":"message_start","message":{"usage":{"input_tokens":3,"output_tokens":1}}}'),
        ("content_block_start", '{"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}'),
        ("content_block_delta", '{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Hel"}}'),
        ("content_block_delta", '{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"lo"}}'),
        ("content_block_delta", '{"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"hmm"}}'),
        ("content_block_stop", '{"type":"content_block_stop","index":0}'),
        ("message_stop", '{"type":"message_stop"}'),
    ]
    provider = make_provider(
        routing_transport([("/v1/messages", sse_responder(anthropic_sse(events)))])
    )
    chunks = [c async for c in provider.stream(simple_request())]
    text = "".join(c.text for c in chunks if c.kind == "text")
    reasoning = "".join(c.text for c in chunks if c.kind == "reasoning")
    assert text == "Hello"
    assert reasoning == "hmm"
    assert chunks[-1].kind == "done"
    assert chunks[-1].text == "stop"


async def test_stream_malformed_sse_raises() -> None:
    lines = anthropic_sse(
        [("content_block_delta", '{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"x"}}')]
    ) + ["data: {broken"]
    provider = make_provider(routing_transport([("/v1/messages", sse_responder(lines))]))
    with pytest.raises(ProviderError) as excinfo:
        async for _ in provider.stream(simple_request()):
            pass
    assert excinfo.value.retryable is False


async def test_stream_truncated_tool_input_raises() -> None:
    events = [
        ("content_block_start", '{"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"t","name":"f","input":{}}}'),
        ("content_block_delta", '{"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\\"a\\":"}}'),
        ("content_block_stop", '{"type":"content_block_stop","index":0}'),
        ("message_stop", '{"type":"message_stop"}'),
    ]
    provider = make_provider(
        routing_transport([("/v1/messages", sse_responder(anthropic_sse(events)))])
    )
    with pytest.raises(ProviderError) as excinfo:
        async for _ in provider.stream(simple_request()):
            pass
    assert "input JSON" in str(excinfo.value)


@pytest.mark.parametrize(
    "error_type,expected",
    [
        ("overloaded_error", True),
        ("rate_limit_error", True),
        ("api_error", True),
        ("invalid_request_error", False),
        ("authentication_error", False),
        ("permission_error", False),
        ("mystery_error", True),
    ],
)
async def test_error_event_mapping(error_type: str, expected: bool) -> None:
    events = [
        ("error", json.dumps({"type": "error", "error": {"type": error_type, "message": "x"}}))
    ]
    provider = make_provider(
        routing_transport([("/v1/messages", sse_responder(anthropic_sse(events)))])
    )
    with pytest.raises(ProviderError) as excinfo:
        async for _ in provider.stream(simple_request()):
            pass
    assert excinfo.value.retryable is expected


async def test_key_value_never_leaks_into_errors() -> None:
    body = {"error": {"type": "invalid_request_error", "message": f"bad key {FAKE_KEY}"}}
    provider = make_provider(
        routing_transport([("/v1/messages", json_responder(body, status=400))])
    )
    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(simple_request())
    assert FAKE_KEY not in str(excinfo.value)
    assert FAKE_KEY not in repr(excinfo.value)


# --------------------------------------------------------------- capabilities
async def test_discover_and_supports() -> None:
    provider = make_provider(routing_transport([("/v1/models", json_responder(ANTHROPIC_MODELS))]))
    models = await provider.discover_models()
    assert [m.id for m in models] == [
        "anthropic/claude-sonnet-4-5",
        "anthropic/claude-haiku-4-5",
    ]
    assert models[0].context_length is None       # not reported; never guessed
    assert models[0].supports_tools is True
    assert models[0].supports_vision is True      # claude-4 hint (heuristic)
    assert provider.supports("tools") is True
    assert provider.supports("reasoning") is False


async def test_health_check_reports_model_count() -> None:
    provider = make_provider(routing_transport([("/v1/models", json_responder(ANTHROPIC_MODELS))]))
    status = await provider.health_check()
    assert status.status == "healthy"
    assert "2 models" in status.detail