"""Model identity + chat-capability tests.

Real-world behaviors locked in:
- vendors' /models lists sometimes embed their own provider name in the id
  ("nvidia/llama-..." served by provider "nvidia") — the internal id must not
  double-prefix, and the exact wire model name must round-trip;
- non-conversational model families (guard/guardrail, embeddings, rerank,
  ASR/TTS, detectors) are marked chat_capable=false and routing refuses them.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas.contracts import ChatMessage, CompletionRequest, RouteRequest
from atlas.core.config import Settings
from atlas.core.db import Database
from atlas.providers.openai_compat import OpenAICompatibleProvider
from atlas.routing.policy import RoutingError, RoutingEngine

from provider_test_support import FAKE_KEY, json_responder, routing_transport


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path)


VENDOR_PREFIXED_MODELS = {
    "data": [
        {"id": "nvidia/llama-3.1-nemoguard-8b-topic-control", "owned_by": "nvidia"},
        {"id": "moonshotai/kimi-k3.1-pro", "context_length": 1048576},
        {"id": "text-embedding-3-large"},
    ]
}


def make_provider(settings: Settings) -> OpenAICompatibleProvider:
    transport = routing_transport([("/models", json_responder(VENDOR_PREFIXED_MODELS))])
    return OpenAICompatibleProvider(
        name="nvidia", base_url="https://integrate.api.nvidia.com/v1",
        api_key=FAKE_KEY, settings=settings, transport=transport,
    )


async def test_discovery_keeps_vendor_prefixed_ids_unsplit(settings: Settings) -> None:
    provider = make_provider(settings)

    models = await provider.discover_models()
    ids = sorted(m.id for m in models)

    # A vendor id already carrying the provider name is kept verbatim (no
    # "nvidia/nvidia/..."); other vendor ids get exactly one provider prefix.
    assert ids == [
        "nvidia/llama-3.1-nemoguard-8b-topic-control",
        "nvidia/moonshotai/kimi-k3.1-pro",
        "nvidia/text-embedding-3-large",
    ]
    assert not any(m.id.startswith("nvidia/nvidia/") for m in models)


async def test_wire_model_name_round_trips(settings: Settings) -> None:
    provider = make_provider(settings)
    await provider.discover_models()

    # Wire name for the vendor-prefixed id is the id as listed by the endpoint.
    req = CompletionRequest(
        messages=[ChatMessage(role="user", content="hi")],
        model="nvidia/llama-3.1-nemoguard-8b-topic-control",
        provider="nvidia",
    )
    assert provider._payload_model(req) == "nvidia/llama-3.1-nemoguard-8b-topic-control"

    # Wire name for a normal vendor id keeps only the provider prefix stripped.
    req2 = CompletionRequest(
        messages=[ChatMessage(role="user", content="hi")],
        model="nvidia/moonshotai/kimi-k3.1-pro",
        provider="nvidia",
    )
    assert provider._payload_model(req2) == "moonshotai/kimi-k3.1-pro"


async def test_non_chat_families_are_marked(settings: Settings) -> None:
    provider = make_provider(settings)
    models = await provider.discover_models()
    by_id = {m.id: m for m in models}

    assert by_id["nvidia/llama-3.1-nemoguard-8b-topic-control"].extra[
        "chat_capable"
    ] is False
    assert by_id["nvidia/text-embedding-3-large"].extra["chat_capable"] is False
    assert by_id["nvidia/moonshotai/kimi-k3.1-pro"].extra["chat_capable"] is True


async def test_routing_refuses_non_chat_families(tmp_path: Path, settings: Settings) -> None:
    db = await Database(tmp_path / "atlas.db").connect()
    await db.execute(
        "INSERT INTO providers (name, kind, base_url, key_env, status, detail)"
        " VALUES ('nvidia', 'openai_compatible', 'https://x.test/v1', 'NVIDIA_API_KEY', 'healthy', '')"
    )
    rows = [
        ("nvidia/llama-3.1-nemoguard-8b-topic-control", '{"chat_capable": false}', 1000),
        ("nvidia/moonshotai/kimi-k3.1-pro", '{"chat_capable": true}', 1048576),
    ]
    for model_id, extra, context in rows:
        await db.execute(
            "INSERT INTO models (id, provider, display_name, supports_tools, context_length, extra, discovered_at, last_seen_at)"
            " VALUES (?, 'nvidia', ?, 1, ?, ?, '2020-01-01T00:00:00', '2020-01-01T00:00:00')",
            (model_id, model_id, context, extra),
        )
    router = RoutingEngine(db, providers=None, settings=settings)  # type: ignore[arg-type]

    decision = await router.route(RouteRequest(task_type="chat", needs_tools=True))
    assert decision.model == "nvidia/moonshotai/kimi-k3.1-pro"

    # With the only conversational model excluded, routing refuses to fabricate
    # a pick and raises — the guard family is never a fallback for chat.
    with pytest.raises(RoutingError):
        await router.route(
            RouteRequest(
                task_type="chat",
                needs_tools=True,
                exclude=["nvidia/moonshotai/kimi-k3.1-pro"],
            )
        )
    await db.close()