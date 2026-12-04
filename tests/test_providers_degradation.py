"""Adaptive degradation + model-level fallback tests.

Covers the real-world failure the mock-based provider suite could not see:
some endpoints reject specific parameter combinations with HTTP 400 (observed:
tools + tool_choice + stream_options together) and others go temporarily
overloaded (503). The provider must degrade the payload, learn the rejected
capability, and the registry must be able to serve from another model — no
task dies from one flaky endpoint.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas.contracts import ChatMessage, CompletionRequest, ProviderError
from atlas.core.config import Settings
from atlas.core.db import Database
from atlas.providers.openai_compat import OpenAICompatibleProvider
from atlas.providers.registry import ProviderRegistry

from provider_test_support import (
    FAKE_KEY,
    OAI_COMPLETION,
    json_responder,
    oai_sse,
    openai_stream_events,
    sse_responder,
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "fs.read",
            "description": "Read a file",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    }
]


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path)


def tooled_request(model: str = "step-5-preview", provider: str = "alpha") -> CompletionRequest:
    return CompletionRequest(
        messages=[ChatMessage(role="user", content="hello")],
        model=model,
        provider=provider,
        tools=TOOLS,
        temperature=0.4,
        max_tokens=64,
    )


def body_recording_transport(
    responses: list[Callable[[httpx.Request], httpx.Response]],
    bodies: list[dict] | None = None,
) -> httpx.MockTransport:
    """Serve `responses` in order (last one repeats); record request bodies."""
    state = {"n": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if bodies is not None:
            bodies.append(json.loads(request.content.decode("utf-8")))
        index = min(state["n"], len(responses) - 1)
        state["n"] += 1
        return responses[index](request)

    return httpx.MockTransport(handler)


def make_provider(settings: Settings, transport: httpx.MockTransport) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        name="alpha", base_url="https://alpha.test/v1", api_key=FAKE_KEY,
        settings=settings, transport=transport,
    )


# ------------------------------------------------------- degradation ladder

async def test_complete_drops_tools_on_400(settings: Settings) -> None:
    bodies: list[dict] = []
    transport = body_recording_transport(
        [json_responder({"error": {"message": "Invalid request"}}, status=400),
         json_responder(OAI_COMPLETION)],
        bodies=bodies,
    )
    provider = make_provider(settings, transport)

    result = await provider.complete(tooled_request())

    assert result.content == "Hello from the mock."
    assert len(bodies) == 2
    assert "tools" in bodies[0] and "tool_choice" in bodies[0]
    assert "tools" not in bodies[1] and "tool_choice" not in bodies[1]
    assert provider.drain_downgrades() == {"step-5-preview": ["tools"]}


async def test_stream_drops_stream_options_on_400(settings: Settings) -> None:
    bodies: list[dict] = []
    transport = body_recording_transport(
        [json_responder({"error": {"message": "Invalid request"}}, status=400),
         sse_responder(oai_sse(openai_stream_events()))],
        bodies=bodies,
    )
    provider = make_provider(settings, transport)

    chunks = [c async for c in provider.stream(tooled_request())]

    assert any(c.kind == "tool_call" for c in chunks)
    assert "stream_options" in bodies[0] and "tools" in bodies[0]
    assert "stream_options" not in bodies[1] and "tools" in bodies[1]
    assert provider.drain_downgrades() == {"step-5-preview": ["stream_options"]}


async def test_degradation_exhausts_ladder_then_raises(settings: Settings) -> None:
    counter: list[int] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        counter.append(1)
        return httpx.Response(400, json={"error": {"message": "Invalid request"}})

    provider = make_provider(settings, httpx.MockTransport(handler))

    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(tooled_request())

    assert excinfo.value.status == 400
    # Non-stream payload: tools dropped once, ladder then empty -> raise.
    assert len(counter) == 2
    assert provider.drain_downgrades() == {"step-5-preview": ["tools"]}


async def test_stream_ladder_drops_stream_options_then_tools(settings: Settings) -> None:
    bodies: list[dict] = []
    transport = body_recording_transport(
        [
            json_responder({"error": {"message": "Invalid request"}}, status=400),
            json_responder({"error": {"message": "Invalid request"}}, status=400),
            sse_responder(oai_sse(openai_stream_events())),
        ],
        bodies=bodies,
    )
    provider = make_provider(settings, transport)

    chunks = [c async for c in provider.stream(tooled_request())]

    assert any(c.kind == "tool_call" for c in chunks)
    assert "stream_options" in bodies[0]
    assert "stream_options" not in bodies[1] and "tools" in bodies[1]
    assert "tools" not in bodies[2] and "tool_choice" not in bodies[2]
    assert provider.drain_downgrades() == {
        "step-5-preview": ["stream_options", "tools"]
    }


# ------------------------------------------------ registry capability learning

async def _seed_alpha_with_model(db: Database, model: str = "model-x") -> None:
    await db.execute(
        "INSERT INTO providers (name, kind, base_url, key_env, status, detail)"
        " VALUES ('alpha', 'openai_compatible', 'https://alpha.test/v1', 'NVIDIA_API_KEY', 'unknown', '')"
    )
    await db.execute(
        "INSERT INTO models (id, provider, display_name, supports_tools, discovered_at, last_seen_at)"
        " VALUES (?, 'alpha', ?, 1, '2020-01-01T00:00:00', '2020-01-01T00:00:00')",
        (f"alpha/{model}", model),
    )


async def test_registry_persists_learned_tools_rejection(
    tmp_path: Path, settings: Settings
) -> None:
    db = await Database(tmp_path / "atlas.db").connect()
    await _seed_alpha_with_model(db)
    transport = body_recording_transport(
        [json_responder({"error": {"message": "Invalid request"}}, status=400),
         json_responder(OAI_COMPLETION)]
    )
    registry = ProviderRegistry(db, settings, transport=transport)
    registry._providers["alpha"] = make_provider(settings, transport)

    result = await registry.complete(tooled_request(model="model-x"))
    assert result.content == "Hello from the mock."

    row = await db.fetch_one("SELECT * FROM models WHERE id = 'alpha/model-x'")
    assert row["supports_tools"] == 0
    extra = json.loads(row["extra"] or "{}")
    assert extra["rejected_features"] == ["tools"]
    await db.close()


# ------------------------------------------------------- model-level fallback

async def _seed_two_models_on_one_provider(db: Database) -> None:
    await _seed_alpha_with_model(db, "model-x")
    await db.execute(
        "INSERT INTO models (id, provider, display_name, discovered_at, last_seen_at)"
        " VALUES ('alpha/other-model', 'alpha', 'other-model', '2020-01-01T00:00:00', '2020-01-01T00:00:00')"
    )


def _overload_model_x_transport() -> tuple[httpx.MockTransport, list[dict]]:
    """503 for model-x, 200 for anything else. Records request bodies."""
    bodies: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if body.get("model") == "model-x":
            return httpx.Response(503, json={"error": "overloaded"})
        return httpx.Response(200, json=OAI_COMPLETION)

    return httpx.MockTransport(handler), bodies


async def test_model_fallback_serves_completion(tmp_path: Path, settings: Settings) -> None:
    db = await Database(tmp_path / "atlas.db").connect()
    await _seed_two_models_on_one_provider(db)
    os.environ["NVIDIA_API_KEY"] = FAKE_KEY
    transport, bodies = _overload_model_x_transport()
    registry = ProviderRegistry(db, settings, transport=transport)
    registry._providers["alpha"] = make_provider(settings, transport)

    async def fallback(req: Any, exclude: list[str]) -> list[str]:
        return ["alpha/other-model"]

    registry.set_model_fallback(fallback)

    result = await registry.complete(
        CompletionRequest(
            messages=[ChatMessage(role="user", content="hi")],
            model="alpha/model-x",
            provider="alpha",
        )
    )
    assert result.content == "Hello from the mock."
    assert bodies[-1]["model"] == "other-model"   # actually served by the alternative
    await db.close()


async def test_model_fallback_serves_stream(tmp_path: Path, settings: Settings) -> None:
    db = await Database(tmp_path / "atlas.db").connect()
    await _seed_two_models_on_one_provider(db)
    os.environ["NVIDIA_API_KEY"] = FAKE_KEY
    bodies: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if body.get("model") == "model-x":
            return httpx.Response(503, json={"error": "overloaded"})
        events = "".join(f"data: {e}\n" for e in openai_stream_events()) + "data: [DONE]\n"
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=events
        )

    registry = ProviderRegistry(db, settings, transport=httpx.MockTransport(handler))
    registry._providers["alpha"] = make_provider(settings, httpx.MockTransport(handler))

    async def fallback(req: Any, exclude: list[str]) -> list[str]:
        return ["alpha/other-model"]

    registry.set_model_fallback(fallback)

    chunks = [
        c
        async for c in registry.stream(
            CompletionRequest(
                messages=[ChatMessage(role="user", content="hi")],
                model="alpha/model-x",
                provider="alpha",
            )
        )
    ]
    assert any(c.kind == "tool_call" for c in chunks)
    assert bodies[-1]["model"] == "other-model"
    await db.close()


async def test_no_fallback_configured_raises_after_providers_exhaust(
    tmp_path: Path, settings: Settings
) -> None:
    db = await Database(tmp_path / "atlas.db").connect()
    await _seed_alpha_with_model(db)
    os.environ["NVIDIA_API_KEY"] = FAKE_KEY

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "overloaded"})

    registry = ProviderRegistry(db, settings, transport=httpx.MockTransport(handler))
    registry._providers["alpha"] = make_provider(settings, httpx.MockTransport(handler))

    with pytest.raises(ProviderError) as excinfo:
        await registry.complete(tooled_request(model="model-x"))
    assert excinfo.value.retryable is True
    await db.close()