"""Shared fakes for the provider tests — NO real network anywhere.

Every adapter under test takes an injectable ``httpx`` transport, so the tests
bind ``httpx.MockTransport`` handlers that answer canned JSON/SSE bodies and
record which URLs were hit. The fake credential below is deliberately a
recognisable literal so tests can assert it never leaks into error strings.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

import httpx

# Make this module importable no matter how pytest imports the test files.
sys.path.insert(0, str(Path(__file__).resolve().parent))

FAKE_KEY = "sk-fake-ATLAS-TESTKEY-9f8e7d6c-never-log-me"
FAKE_KEY_2 = "sk-fake-ATLAS-TESTKEY-2-abcdef0123456789"


def json_responder(payload: Any, status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=payload)

    return handler


def sse_responder(
    lines: list[str], status: int = 200
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        body = "".join(f"{line}\n" for line in lines).encode("utf-8")
        return httpx.Response(
            status,
            headers={"content-type": "text/event-stream"},
            content=body,
        )

    return handler


def text_responder(
    body: str, status: int = 200, content_type: str = "text/plain"
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"content-type": content_type}, content=body)

    return handler


def routing_transport(
    routes: list[tuple[str, Callable[[httpx.Request], httpx.Response]]],
    calls: list[str] | None = None,
) -> httpx.MockTransport:
    """Dispatch on a substring of the request URL; record every hit."""

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if calls is not None:
            calls.append(url)
        for pattern, responder in routes:
            if pattern in url:
                return responder(request)
        return httpx.Response(404, json={"error": {"message": f"no route for {url}"}})

    return httpx.MockTransport(handler)


def oai_sse(events: list[str]) -> list[str]:
    """OpenAI-style SSE: bare ``data:`` lines (no ``event:`` prefix)."""
    return [f"data: {event}" for event in events] + ["data: [DONE]"]


def anthropic_sse(pairs: list[tuple[str, str]]) -> list[str]:
    """Anthropic-style SSE: ``event:`` line followed by ``data:`` line."""
    lines: list[str] = []
    for event, data in pairs:
        lines.append(f"event: {event}")
        lines.append(f"data: {data}")
    return lines


MODELS_DATA_SHAPE = {
    "object": "list",
    "data": [
        {
            "id": "step-5-preview",
            "object": "model",
            "created": 1730000000,
            "owned_by": "nvidia",
            "context_length": 1000000,
        },
        {
            # deliberately hint-free: no id/name substring triggers a heuristic
            "id": "meta/mystery-model-1",
            "object": "model",
            "created": 1730000001,
            "owned_by": "meta",
        },
    ],
}

MODELS_BARE_SHAPE = [
    {"id": "step-5-preview", "name": "Step 5 Preview", "max_context_length": 1000000},
    {"id": "meta/mystery-model-1", "name": "Mystery Model 1"},
]

OAI_COMPLETION = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "model": "step-5-preview",
    "choices": [
        {
            "index": 0,
            "message": {
                "role": "assistant",
                "content": "Hello from the mock.",
                "tool_calls": [
                    {
                        "id": "call_abc",
                        "type": "function",
                        "function": {
                            "name": "fs.read",
                            "arguments": '{"path": "README.md"}',
                        },
                    }
                ],
            },
            "finish_reason": "tool_calls",
        }
    ],
    "usage": {
        "prompt_tokens": 11,
        "completion_tokens": 7,
        "completion_tokens_details": {"reasoning_tokens": 3},
    },
}

ANTHROPIC_COMPLETION = {
    "id": "msg_01",
    "type": "message",
    "role": "assistant",
    "model": "claude-sonnet-4-5",
    "content": [
        {"type": "text", "text": "Reading the file."},
        {"type": "tool_use", "id": "toolu_01", "name": "fs.read", "input": {"path": "a.txt"}},
    ],
    "stop_reason": "tool_use",
    "usage": {"input_tokens": 9, "output_tokens": 4},
}

ANTHROPIC_MODELS = {
    "data": [
        {"type": "model", "id": "claude-sonnet-4-5", "display_name": "Claude Sonnet 4.5"},
        {"type": "model", "id": "claude-haiku-4-5", "display_name": "Claude Haiku 4.5"},
    ],
    "has_more": False,
}


def openai_stream_events() -> list[str]:
    """Tool call split across three SSE chunks + usage + finish_reason."""
    return [
        '{"id":"c1","object":"chat.completion.chunk","choices":[{"index":0,'
        '"delta":{"role":"assistant","tool_calls":[{"index":0,"id":"call_abc",'
        '"type":"function","function":{"name":"fs.read","arguments":""}}]}}]}',
        '{"id":"c1","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,'
        '"function":{"arguments":"{\\"pa"}}]}}]}',
        '{"id":"c1","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,'
        '"function":{"arguments":"th\\": \\"README.md\\"}"}}]}}]}',
        '{"id":"c1","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}',
        '{"id":"c1","choices":[],"usage":{"prompt_tokens":12,"completion_tokens":6}}',
    ]


def anthropic_stream_events() -> list[tuple[str, str]]:
    """tool_use block streamed as input_json_delta fragments + usage."""
    return [
        (
            "message_start",
            '{"type":"message_start","message":{"id":"msg_1","type":"message",'
            '"usage":{"input_tokens":7,"output_tokens":1}}}',
        ),
        (
            "content_block_start",
            '{"type":"content_block_start","index":0,"content_block":{"type":"tool_use",'
            '"id":"toolu_01","name":"fs.read","input":{}}}',
        ),
        (
            "content_block_delta",
            '{"type":"content_block_delta","index":0,'
            '"delta":{"type":"input_json_delta","partial_json":"{\\"path\\":"}}',
        ),
        (
            "content_block_delta",
            '{"type":"content_block_delta","index":0,'
            '"delta":{"type":"input_json_delta","partial_json":"\\"a.txt\\"}"}}',
        ),
        ("content_block_stop", '{"type":"content_block_stop","index":0}'),
        (
            "message_delta",
            '{"type":"message_delta","delta":{"stop_reason":"tool_use"},'
            '"usage":{"output_tokens":12}}',
        ),
        ("message_stop", '{"type":"message_stop"}'),
    ]