"""Provider registry tests — no provider objects escape MockTransport.

Covers: key-gated seeding, skipping providers with no verified base_url,
discovery upsert + non-aborting failure loop, health-check status writes, and
fallback execution (429 falls through, 401 does not) including that the fake
credential never appears in any error string.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import AsyncIterator

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas.contracts import (
    ChatMessage,
    CompletionChunk,
    CompletionRequest,
    ProviderError,
    ProviderKind,
)
from atlas.core.config import Settings
from atlas.core.db import Database
from atlas.providers.registry import ProviderRegistry, build_provider_registry

from provider_test_support import (
    FAKE_KEY,
    FAKE_KEY_2,
    MODELS_DATA_SHAPE,
    OAI_COMPLETION,
    json_responder,
    oai_sse,
    openai_stream_events,
    routing_transport,
    sse_responder,
)

PROVIDER_KEY_VARS = (
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "NOUS_API_KEY",
    "ANTHROPIC_API_KEY",
    "NVIDIA_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "XAI_API_KEY",
    "GLM_API_KEY",
    "ZAI_API_KEY",
    "KIMI_API_KEY",
    "MINIMAX_API_KEY",
    "HF_TOKEN",
    "ATLAS_OLLAMA_ENABLED",
    "OLLAMA_HOST",
)


@pytest.fixture()
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the vars a test sets exist — nothing inherited from the shell."""
    for name in PROVIDER_KEY_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = Database(tmp_path / "atlas.db")
    await database.connect()
    yield database
    await database.close()


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path)


async def seed_provider_row(
    db: Database,
    name: str,
    base_url: str,
    key_env: str | None,
    kind: str = "openai_compatible",
) -> None:
    await db.execute(
        """
        INSERT OR REPLACE INTO providers (name, kind, base_url, key_env, status, detail, last_check_at)
        VALUES (?, ?, ?, ?, 'unknown', '', NULL)
        """,
        (name, kind, base_url, key_env),
    )


def simple_request(model: str, provider: str | None = None) -> CompletionRequest:
    return CompletionRequest(
        messages=[ChatMessage(role="user", content="hello")],
        model=model,
        provider=provider,
    )


# ----------------------------------------------------------------- seeding
async def test_load_seeds_only_providers_with_env_keys(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY_2)

    registry = ProviderRegistry(db, settings)
    await registry.load()

    # Anthropic is manual-only by standing preference: the key alone must NOT
    # seed it into automatic routing or fallback.
    assert set(registry.names()) == {"nvidia"}
    assert await db.fetch_all("SELECT name FROM providers WHERE name = 'anthropic'") == []
    assert registry.load_notes == []

    nvidia = registry.get("nvidia")
    assert nvidia is not None
    assert nvidia._base_url == "https://integrate.api.nvidia.com/v1"
    assert registry.kinds()["nvidia"] == ProviderKind.OPENAI_COMPATIBLE


async def test_load_seeds_anthropic_only_with_explicit_opt_in(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY_2)
    monkeypatch.setenv("ATLAS_ANTHROPIC_ENABLED", "true")

    registry = ProviderRegistry(db, settings)
    await registry.load()

    assert set(registry.names()) == {"nvidia", "anthropic"}
    rows = await db.fetch_all("SELECT name FROM providers ORDER BY name")
    assert [r["name"] for r in rows] == ["anthropic", "nvidia"]
    anthropic = registry.get("anthropic")
    assert anthropic is not None
    assert anthropic._base_url == "https://api.anthropic.com"
    assert registry.kinds()["anthropic"] == ProviderKind.ANTHROPIC


async def test_load_with_no_keys_loads_nothing(
    db: Database, settings: Settings, clean_env: None
) -> None:
    registry = ProviderRegistry(db, settings)
    await registry.load()
    assert registry.names() == []
    assert await db.fetch_all("SELECT * FROM providers") == []


async def test_load_seeds_keyless_ollama_only_with_opt_in(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    registry = ProviderRegistry(db, settings)
    await registry.load()
    assert "ollama" not in registry.names()          # no key, no opt-in

    monkeypatch.setenv("ATLAS_OLLAMA_ENABLED", "true")
    registry = ProviderRegistry(db, settings)
    await registry.load()
    assert "ollama" in registry.names()
    ollama = registry.get("ollama")
    assert ollama is not None
    assert ollama._base_url == "http://127.0.0.1:11434/v1"
    assert ollama.api_key is None


async def test_load_uses_openrouter_fallback_env_var(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    registry = ProviderRegistry(db, settings)
    await registry.load()
    assert "openrouter" in registry.names()


async def test_load_honours_base_url_override_from_table(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    await db.execute(
        """
        INSERT OR REPLACE INTO providers (name, kind, base_url, key_env, status, detail)
        VALUES ('nvidia', 'openai_compatible', 'https://mirror.test/v1', 'MY_NVIDIA_KEY', 'unknown', '')
        """,
        (),
    )
    monkeypatch.setenv("MY_NVIDIA_KEY", "sk-custom-override-key")
    registry = ProviderRegistry(db, settings)
    await registry.load()
    provider = registry.get("nvidia")
    assert provider is not None
    assert provider._base_url == "https://mirror.test/v1"


async def test_load_skips_provider_without_verified_base_url(
    db: Database, settings: Settings, clean_env: None
) -> None:
    monkeypatch_set = getattr(db, "noop", None)  # keep flake-free if unused
    del monkeypatch_set
    await db.execute(
        """
        INSERT OR REPLACE INTO providers (name, kind, base_url, key_env, status, detail)
        VALUES ('mystery', 'openai_compatible', NULL, NULL, 'unknown', '')
        """,
        (),
    )
    registry = ProviderRegistry(db, settings)
    await registry.load()
    assert registry.names() == []
    assert any("mystery" in note and "base_url" in note for note in registry.load_notes)


async def test_load_skips_provider_with_unset_credential(
    db: Database, settings: Settings, clean_env: None
) -> None:
    await db.execute(
        """
        INSERT OR REPLACE INTO providers (name, kind, base_url, key_env, status, detail)
        VALUES ('nvidia', 'openai_compatible', 'https://integrate.api.nvidia.com/v1',
                'NVIDIA_API_KEY', 'unknown', '')
        """,
        (),
    )
    registry = ProviderRegistry(db, settings)
    await registry.load()
    assert registry.names() == []
    assert any("NVIDIA_API_KEY" in note for note in registry.load_notes)


# -------------------------------------------------------------- discovery
async def test_discover_all_upserts_models(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    transport = routing_transport([("/models", json_responder(MODELS_DATA_SHAPE))])
    registry = await build_provider_registry(db, settings, transport=transport)

    counts = await registry.discover_all()
    assert counts == {"nvidia": 2}

    rows = await registry.model_rows("nvidia")
    assert [r["id"] for r in rows] == [
        "nvidia/meta/mystery-model-1",
        "nvidia/step-5-preview",
    ]
    assert rows[0]["context_length"] is None
    assert rows[1]["context_length"] == 1000000

    # A second discovery refreshes last_seen_at without duplicating rows.
    await db.execute(
        "UPDATE models SET last_seen_at = '2000-01-01T00:00:00' WHERE provider = 'nvidia'"
    )
    counts = await registry.discover_all()
    assert counts == {"nvidia": 2}
    rows_again = await registry.model_rows("nvidia")
    assert len(rows_again) == 2
    assert all(r["last_seen_at"] != "2000-01-01T00:00:00" for r in rows_again)


async def test_discover_all_failure_never_aborts_the_loop(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    monkeypatch.setenv("OPENROUTER_API_KEY", FAKE_KEY_2)
    transport = routing_transport(
        [
            ("integrate.api.nvidia.com", json_responder({"error": "boom"}, status=500)),
            ("openrouter.ai", json_responder(MODELS_DATA_SHAPE)),
        ]
    )
    registry = await build_provider_registry(db, settings, transport=transport)
    counts = await registry.discover_all()
    assert counts == {"nvidia": 0, "openrouter": 2}


# ------------------------------------------------------------------ health
async def test_health_check_all_updates_provider_rows(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    transport = routing_transport([("/models", json_responder(MODELS_DATA_SHAPE))])
    registry = await build_provider_registry(db, settings, transport=transport)

    statuses = await registry.health_check_all()
    assert [s.provider for s in statuses] == ["nvidia"]
    assert statuses[0].status == "healthy"

    row = await db.fetch_one("SELECT * FROM providers WHERE name = 'nvidia'")
    assert row["status"] == "healthy"
    assert row["last_check_at"] is not None
    assert "2 models" in row["detail"]


async def test_health_check_all_marks_provider_down(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    transport = routing_transport([("/models", json_responder({"error": "x"}, status=500))])
    registry = await build_provider_registry(db, settings, transport=transport)
    statuses = await registry.health_check_all()
    assert statuses[0].status == "down"
    row = await db.fetch_one("SELECT status FROM providers WHERE name = 'nvidia'")
    assert row["status"] == "down"


# -------------------------------------------------------------- fallback
async def two_provider_registry(
    db: Database, settings: Settings, transport: httpx.MockTransport
) -> ProviderRegistry:
    await seed_provider_row(db, "alpha", "https://alpha.test/v1", "ALPHA_KEY")
    await seed_provider_row(db, "beta", "https://beta.test/v1", "BETA_KEY")
    registry = ProviderRegistry(db, settings, transport=transport)
    await registry.load()
    assert set(registry.names()) == {"alpha", "beta"}
    return registry


async def seed_model_rows(db: Database) -> None:
    """Model rows need their provider row to exist first (FK)."""
    await db.execute(
        "INSERT OR IGNORE INTO providers (name, kind, base_url, key_env, status, detail)"
        " VALUES ('alpha', 'openai_compatible', 'https://alpha.test/v1', 'ALPHA_KEY', 'unknown', '')",
        (),
    )
    await db.execute(
        "INSERT OR IGNORE INTO providers (name, kind, base_url, key_env, status, detail)"
        " VALUES ('beta', 'openai_compatible', 'https://beta.test/v1', 'BETA_KEY', 'unknown', '')",
        (),
    )
    for provider, model in (("alpha", "model-x"), ("beta", "model-x")):
        await db.execute(
            """
            INSERT OR REPLACE INTO models (id, provider, display_name, discovered_at, last_seen_at)
            VALUES (?, ?, ?, '2020-01-01T00:00:00', '2020-01-01T00:00:00')
            """,
            (f"{provider}/{model}", provider, model),
        )


async def test_complete_falls_back_on_retryable_429(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("ALPHA_KEY", FAKE_KEY)
    monkeypatch.setenv("BETA_KEY", FAKE_KEY_2)
    await seed_model_rows(db)
    calls: list[str] = []
    transport = routing_transport(
        [
            ("alpha.test", json_responder({"error": {"message": "slow down"}}, status=429)),
            ("beta.test", json_responder(OAI_COMPLETION)),
        ],
        calls=calls,
    )
    registry = await two_provider_registry(db, settings, transport)

    result = await registry.complete(simple_request("alpha/model-x", provider="alpha"))
    assert result.provider == "beta"
    assert result.content == "Hello from the mock."
    assert any("alpha.test" in url for url in calls)
    assert any("beta.test" in url for url in calls)

    alpha_row = await db.fetch_one("SELECT * FROM models WHERE id = 'alpha/model-x'")
    assert alpha_row["failure_count"] == 1
    beta_row = await db.fetch_one("SELECT * FROM models WHERE id = 'beta/model-x'")
    assert beta_row["failure_count"] == 0
    assert beta_row["status"] == "healthy"


async def test_complete_does_not_fall_back_on_401(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("ALPHA_KEY", FAKE_KEY)
    monkeypatch.setenv("BETA_KEY", FAKE_KEY_2)
    calls: list[str] = []
    transport = routing_transport(
        [
            ("alpha.test", json_responder({"error": {"message": f"bad key {FAKE_KEY}"}}, status=401)),
            ("beta.test", json_responder(OAI_COMPLETION)),
        ],
        calls=calls,
    )
    registry = await two_provider_registry(db, settings, transport)

    with pytest.raises(ProviderError) as excinfo:
        await registry.complete(simple_request("alpha/model-x", provider="alpha"))
    assert excinfo.value.retryable is False
    assert FAKE_KEY not in str(excinfo.value)
    assert not any("beta.test" in url for url in calls), "401 must not trigger fallback"


async def test_complete_prefers_healthy_providers_when_no_order_given(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("ALPHA_KEY", FAKE_KEY)
    monkeypatch.setenv("BETA_KEY", FAKE_KEY_2)
    calls: list[str] = []
    transport = routing_transport(
        [
            ("alpha.test", json_responder(OAI_COMPLETION)),
            ("beta.test", json_responder(OAI_COMPLETION)),
        ],
        calls=calls,
    )
    registry = await two_provider_registry(db, settings, transport)
    await db.execute("UPDATE providers SET status = 'down' WHERE name = 'alpha'")
    await db.execute("UPDATE providers SET status = 'healthy' WHERE name = 'beta'")

    result = await registry.complete(simple_request("beta/model-x"))
    assert result.provider == "beta"
    assert calls[0].startswith("https://beta.test")


async def test_complete_honours_explicit_order(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("ALPHA_KEY", FAKE_KEY)
    monkeypatch.setenv("BETA_KEY", FAKE_KEY_2)
    calls: list[str] = []
    transport = routing_transport(
        [
            ("alpha.test", json_responder({"error": "down"}, status=503)),
            ("beta.test", json_responder(OAI_COMPLETION)),
        ],
        calls=calls,
    )
    registry = await two_provider_registry(db, settings, transport)
    result = await registry.complete(simple_request("beta/model-x"), order=["beta", "alpha"])
    assert result.provider == "beta"
    assert calls[0].startswith("https://beta.test")


async def test_complete_raises_last_error_when_all_fail(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("ALPHA_KEY", FAKE_KEY)
    monkeypatch.setenv("BETA_KEY", FAKE_KEY_2)
    transport = routing_transport(
        [("/v1/chat/completions", json_responder({"error": "nope"}, status=500))]
    )
    registry = await two_provider_registry(db, settings, transport)
    with pytest.raises(ProviderError) as excinfo:
        await registry.complete(simple_request("alpha/model-x"))
    assert excinfo.value.retryable is True


async def test_complete_with_no_providers_raises(
    db: Database, settings: Settings, clean_env: None
) -> None:
    registry = ProviderRegistry(db, settings)
    await registry.load()
    with pytest.raises(ProviderError) as excinfo:
        await registry.complete(simple_request("nvidia/model-x"))
    assert excinfo.value.retryable is False


# --------------------------------------------------------------- streaming
async def test_stream_falls_back_before_first_chunk(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("ALPHA_KEY", FAKE_KEY)
    monkeypatch.setenv("BETA_KEY", FAKE_KEY_2)
    transport = routing_transport(
        [
            ("alpha.test", json_responder({"error": "rate limited"}, status=429)),
            ("beta.test", sse_responder(oai_sse(openai_stream_events()))),
        ]
    )
    registry = await two_provider_registry(db, settings, transport)
    chunks = [c async for c in registry.stream(simple_request("alpha/model-x", provider="alpha"))]
    assert any(c.kind == "tool_call" for c in chunks)
    assert all(c.provider == "beta" for c in chunks)


async def test_stream_commits_to_provider_after_first_chunk(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("ALPHA_KEY", FAKE_KEY)
    monkeypatch.setenv("BETA_KEY", FAKE_KEY_2)
    calls: list[str] = []
    # Alpha produces one good chunk then breaks mid-SSE: no silent switch.
    # The malformed line must come BEFORE [DONE] or the stream simply ends.
    broken = [
        'data: {"choices":[{"index":0,"delta":{"content":"partial"}}]}',
        "data: {broken json",
        "data: [DONE]",
    ]
    transport = routing_transport(
        [
            ("alpha.test", sse_responder(broken)),
            ("beta.test", sse_responder(oai_sse(openai_stream_events()))),
        ],
        calls=calls,
    )
    registry = await two_provider_registry(db, settings, transport)
    collected: list[CompletionChunk] = []
    with pytest.raises(ProviderError):
        async for chunk in registry.stream(simple_request("alpha/model-x", provider="alpha")):
            collected.append(chunk)

    assert [c.text for c in collected if c.kind == "text"] == ["partial"]
    assert not any("beta.test" in url for url in calls), "mid-stream switch is forbidden"


async def test_stream_non_retryable_error_does_not_fall_back(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("ALPHA_KEY", FAKE_KEY)
    monkeypatch.setenv("BETA_KEY", FAKE_KEY_2)
    calls: list[str] = []
    transport = routing_transport(
        [
            ("alpha.test", json_responder({"error": f"key {FAKE_KEY} rejected"}, status=401)),
            ("beta.test", sse_responder(oai_sse(openai_stream_events()))),
        ],
        calls=calls,
    )
    registry = await two_provider_registry(db, settings, transport)
    with pytest.raises(ProviderError) as excinfo:
        async for _ in registry.stream(simple_request("alpha/model-x", provider="alpha")):
            pass
    assert excinfo.value.retryable is False
    assert FAKE_KEY not in str(excinfo.value)
    assert not any("beta.test" in url for url in calls)