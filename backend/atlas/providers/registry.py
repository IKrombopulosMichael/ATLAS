"""Provider registry — seeds, discovery, health checks and fallback execution.

The registry is the only place in ATLAS that knows how to turn a *provider
row* (name/kind/base_url/key_env) into a live ``LLMProvider`` object. Keys are
never stored: the row holds the env var NAME, which is resolved per request by
``Settings.resolve_provider_key`` and used only to build headers.

Seeding is **key-gated**: a provider row is created only when its credential
env var is actually set (or, for keyless local endpoints, when the user opts
in). Providers we have no verified ``base_url`` for are skipped at load and
reported back through ``self.load_notes`` instead of being guessed at.
"""
from __future__ import annotations

import os
import time
from dataclasses import replace
from typing import Any, AsyncIterator

import httpx

from atlas.contracts import (
    CompletionChunk,
    CompletionRequest,
    CompletionResult,
    LLMProvider,
    ModelInfo,
    ProviderError,
    ProviderKind,
    ProviderStatus,
    now_iso,
)
from atlas.core.config import Settings
from atlas.core.db import Database, from_json, to_json
from atlas.core.logging import get_logger
from atlas.providers.anthropic import AnthropicProvider
from atlas.providers.openai_compat import OpenAICompatibleProvider

log = get_logger("providers.registry")

# Seed catalogue. base_url values are the vendor-documented endpoints; a
# provider with no verified base_url is NOT listed here and is skipped at load
# until the user adds a row (API/providers table).
SEED_PROVIDERS: dict[str, dict[str, Any]] = {
    "nvidia": {
        "kind": ProviderKind.OPENAI_COMPATIBLE,
        "base_url": "https://integrate.api.nvidia.com/v1",
        "key_env": "NVIDIA_API_KEY",
    },
    "openrouter": {
        "kind": ProviderKind.OPENAI_COMPATIBLE,
        "base_url": "https://openrouter.ai/api/v1",
        "key_env": "OPENROUTER_API_KEY",
    },
    "anthropic": {
        "kind": ProviderKind.ANTHROPIC,
        "base_url": "https://api.anthropic.com",
        "key_env": "ANTHROPIC_API_KEY",
        # Manual-only by standing preference: never enters automatic routing or
        # fallback unless explicitly enabled (ATLAS_ANTHROPIC_ENABLED=true) or
        # added deliberately via the providers table / POST /api/providers.
        "opt_in_env": ("ATLAS_ANTHROPIC_ENABLED",),
    },
    # Keyless local endpoint. Never seeded implicitly: with no credential env
    # var there is nothing to gate on, so the user opts in explicitly via
    # ATLAS_OLLAMA_ENABLED=true / OLLAMA_HOST=<url>, or a providers-table row.
    "ollama": {
        "kind": ProviderKind.OPENAI_COMPATIBLE,
        "base_url": "http://127.0.0.1:11434/v1",
        "key_env": None,
        "opt_in_env": ("ATLAS_OLLAMA_ENABLED", "OLLAMA_HOST"),
    },
}

# Consecutive failures after which a model row is marked down.
_FAILURE_THRESHOLD = 3
_FALSEY = {"0", "false", "no", "off", ""}


class ProviderRegistry:
    """Owns provider instances, discovery, health and fallback execution."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._transport = transport
        self._providers: dict[str, LLMProvider] = {}
        self._kinds: dict[str, ProviderKind] = {}
        # Names intentionally not loaded (no base_url / missing credential) and
        # why — surfaced by the API/inspection layer and the build report.
        self.load_notes: list[str] = []
        # Optional model-level fallback (wired by api/bootstrap with the router):
        # async (req, exclude_model_ids) -> alternative full model ids to try
        # when the routed model's provider fails retryably.
        self._model_fallback: Any = None

    def set_model_fallback(self, fallback: Any) -> None:
        """Install the model-level fallback source (routing-aware)."""
        self._model_fallback = fallback

    async def _fallback_models(self, req: CompletionRequest, exclude: set[str]) -> list[str]:
        """Ask the routing-aware fallback for alternative models (best effort)."""
        if self._model_fallback is None:
            return []
        try:
            candidates = await self._model_fallback(req, sorted(exclude))
        except Exception as exc:  # defensive: fallback must never break a call
            log.warning("model fallback unavailable: %s", exc)
            return []
        models: list[str] = []
        for candidate in candidates or []:
            if not isinstance(candidate, str) or not candidate:
                continue
            if candidate in exclude or candidate in models:
                continue
            provider = candidate.partition("/")[0]
            if provider not in self._providers:
                continue
            models.append(candidate)
        return models

    async def _drain_downgrades(self, provider: LLMProvider, model_id: str) -> None:
        """Persist capability features the endpoint rejected at runtime.

        A 400-forced downgrade (e.g. a model whose endpoint rejects tool
        schemas) is learned once here and stored in `models`, so routing stops
        asking that model for the rejected feature.
        """
        drain = getattr(provider, "drain_downgrades", None)
        if drain is None:
            return
        try:
            drained = drain()
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("could not drain capability downgrades: %s", exc)
            return
        for model_key, features in (drained or {}).items():
            if not model_key or not features:
                continue
            # keys are internal model ids; verify before prefix-guessing
            row_id = model_key
            row = await self.db.fetch_one("SELECT extra FROM models WHERE id = ?", (row_id,))
            if row is None and getattr(provider, "name", ""):
                row_id = f"{provider.name}/{model_key}"
                row = await self.db.fetch_one("SELECT extra FROM models WHERE id = ?", (row_id,))
            if row is None:
                continue
            extra = from_json(row.get("extra") if row else None, {}) or {}
            rejected = extra.setdefault("rejected_features", [])
            for feature in features:
                if feature not in rejected:
                    rejected.append(feature)
            assignments: dict[str, Any] = {"extra": to_json(extra)}
            if "tools" in features:
                assignments["supports_tools"] = 0
            if "vision" in features:
                assignments["supports_vision"] = 0
            await self.db.update("models", "id", row_id, assignments)
            log.info(
                "model %s endpoint rejected %s at runtime; capability disabled",
                row_id, ", ".join(features),
            )

    # ------------------------------------------------------------------ load
    async def load(self) -> None:
        """Seed provider rows for configured providers, then instantiate them."""
        await self._seed_rows()
        rows = await self.db.fetch_all("SELECT * FROM providers ORDER BY name")
        self._providers.clear()
        self._kinds.clear()
        self.load_notes.clear()
        for row in rows:
            name = row.get("name")
            if not name:
                continue
            provider, note = self._instantiate(row)
            if provider is None:
                if note:
                    self.load_notes.append(note)
                continue
            self._providers[name] = provider
            self._kinds[name] = provider.kind

    def _seed_eligible(self) -> list[tuple[str, dict[str, Any]]]:
        """Seed candidates. An `opt_in_env` flag gates the provider EVEN when a
        credential exists (Anthropic is manual-only by preference); otherwise a
        seed requires its credential env var to be set."""
        eligible: list[tuple[str, dict[str, Any]]] = []
        for name, seed in SEED_PROVIDERS.items():
            opt_in = seed.get("opt_in_env") or ()
            if opt_in and not any(_env_flag(var) for var in opt_in):
                continue
            key_env = seed.get("key_env")
            if key_env and self.settings.resolve_provider_key(name) is None:
                continue
            eligible.append((name, seed))
        return eligible

    async def _seed_rows(self) -> None:
        """INSERT OR IGNORE the seed rows — existing rows always win."""
        for name, seed in self._seed_eligible():
            await self.db.execute(
                """
                INSERT OR IGNORE INTO providers
                    (name, kind, base_url, key_env, status, detail, last_check_at)
                VALUES (?, ?, ?, ?, 'unknown', '', NULL)
                """,
                (name, seed["kind"].value, seed.get("base_url"), seed.get("key_env")),
            )

    def _instantiate(self, row: dict[str, Any]) -> tuple[LLMProvider | None, str | None]:
        name = str(row.get("name") or "")
        if not name:
            return None, None
        kind_value = str(row.get("kind") or "")
        base_url = (row.get("base_url") or "").strip()
        key_env = (row.get("key_env") or "").strip() or None
        seed = SEED_PROVIDERS.get(name, {})
        if not base_url:
            base_url = (seed.get("base_url") or "").strip()
        if not base_url:
            note = f"skipped provider '{name}': no verified base_url"
            log.warning(note)
            return None, note
        api_key: str | None = None
        if key_env:
            # The row's key_env is authoritative. Resolve it through the
            # settings catalog — which also covers a provider's fallback env
            # names (openrouter accepts OPENAI_API_KEY) — then directly from
            # the environment for arbitrary env var names.
            api_key = self.settings.resolve_provider_key(key_env)
            if api_key is None:
                api_key = self.settings.resolve_provider_key(name)
            if api_key is None:
                api_key = os.environ.get(key_env) or None
        if api_key is None and key_env:
            note = f"skipped provider '{name}': credential env '{key_env}' is not set"
            log.warning(note)
            return None, note
        try:
            kind = ProviderKind(kind_value)
        except ValueError:
            note = f"skipped provider '{name}': unknown kind '{kind_value}'"
            log.warning(note)
            return None, note
        provider: LLMProvider
        if kind is ProviderKind.ANTHROPIC:
            provider = AnthropicProvider(
                name=name,
                base_url=base_url,
                api_key=api_key,
                settings=self.settings,
                transport=self._transport,
            )
        else:
            provider = OpenAICompatibleProvider(
                name=name,
                base_url=base_url,
                api_key=api_key,
                settings=self.settings,
                transport=self._transport,
            )
        return provider, None

    # ------------------------------------------------------------- discovery
    async def discover_all(self) -> dict[str, int]:
        """Run discovery on every provider; persist to `models`.

        A failing provider never aborts the loop: it is logged and reported
        with a count of 0.
        """
        counts: dict[str, int] = {}
        for name, provider in list(self._providers.items()):
            try:
                models = await provider.discover_models()
            except ProviderError as exc:
                log.warning("discovery failed for %s: %s", name, exc)
                counts[name] = 0
                continue
            except Exception as exc:  # defensive: never abort the loop
                log.warning("discovery error for %s: %s", name, exc)
                counts[name] = 0
                continue
            persisted = 0
            for info in models:
                try:
                    await self._upsert_model(info)
                    persisted += 1
                except Exception as exc:  # pragma: no cover - defensive
                    log.warning("could not persist model %s: %s", info.id, exc)
            counts[name] = persisted
        return counts

    async def _upsert_model(self, info: ModelInfo) -> None:
        now = now_iso()
        await self.db.execute(
            """
            INSERT INTO models (id, provider, display_name, context_length, modalities,
                                supports_tools, supports_vision, supports_reasoning,
                                status, latency_ms_ema, failure_count, source, extra,
                                discovered_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'unknown', NULL, 0, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                provider = excluded.provider,
                display_name = excluded.display_name,
                context_length = excluded.context_length,
                modalities = excluded.modalities,
                supports_tools = excluded.supports_tools,
                supports_vision = excluded.supports_vision,
                supports_reasoning = excluded.supports_reasoning,
                extra = excluded.extra,
                last_seen_at = excluded.last_seen_at
            """,
            (
                info.id,
                info.provider,
                info.display_name,
                info.context_length,
                to_json(info.modalities),
                int(bool(info.supports_tools)),
                int(bool(info.supports_vision)),
                int(bool(info.supports_reasoning)),
                info.source,
                to_json(info.extra),
                info.discovered_at,
                now,
            ),
        )

    # ---------------------------------------------------------------- health
    async def health_check_all(self) -> list[ProviderStatus]:
        """Probe every provider; update providers.status/detail/last_check_at."""
        statuses: list[ProviderStatus] = []
        for name, provider in list(self._providers.items()):
            try:
                status = await provider.health_check()
            except ProviderError as exc:
                status = ProviderStatus(
                    provider=name, kind=provider.kind, status="down", detail=str(exc)
                )
            except Exception as exc:  # pragma: no cover - defensive
                status = ProviderStatus(
                    provider=name,
                    kind=provider.kind,
                    status="down",
                    detail=f"probe error: {exc}",
                )
            await self.db.execute(
                "UPDATE providers SET status = ?, detail = ?, last_check_at = ? WHERE name = ?",
                (status.status, status.detail[:500], status.checked_at, name),
            )
            statuses.append(status)
        return statuses

    async def health_check(self, name: str) -> ProviderStatus | None:
        provider = self._providers.get(name)
        if provider is None:
            return None
        try:
            status = await provider.health_check()
        except ProviderError as exc:
            status = ProviderStatus(
                provider=name, kind=provider.kind, status="down", detail=str(exc)
            )
        await self.db.execute(
            "UPDATE providers SET status = ?, detail = ?, last_check_at = ? WHERE name = ?",
            (status.status, status.detail[:500], status.checked_at, name),
        )
        return status

    # ------------------------------------------------------------- accessors
    def get(self, name: str) -> LLMProvider | None:
        return self._providers.get(name)

    def list(self) -> list[LLMProvider]:
        return list(self._providers.values())

    def kinds(self) -> dict[str, ProviderKind]:
        return dict(self._kinds)

    def names(self) -> list[str]:
        return list(self._providers)

    async def provider_rows(self) -> list[dict]:
        return await self.db.fetch_all("SELECT * FROM providers ORDER BY name")

    async def model_rows(self, provider: str | None = None) -> list[dict]:
        if provider:
            return await self.db.fetch_all(
                "SELECT * FROM models WHERE provider = ? ORDER BY id", (provider,)
            )
        return await self.db.fetch_all("SELECT * FROM models ORDER BY id")

    # ------------------------------------------------------------- execution
    @staticmethod
    def _attempt_model_id(req: CompletionRequest, provider: str) -> str:
        """The `models` row an attempt on `provider` actually corresponds to.

        ``req.model`` may carry a provider prefix for a *different* provider
        ("nvidia/foo" served by openrouter); tracking must follow the provider
        that actually ran, not the one that was asked for.
        """
        model = req.model or ""
        bare = model.partition("/")[2] if "/" in model else model
        return f"{provider}/{bare}" if bare else f"{provider}/"

    async def complete(
        self, req: CompletionRequest, order: list[str] | None = None
    ) -> CompletionResult:
        """Run completion through `order`, then the remaining providers.

        Retryable ``ProviderError`` moves to the next provider; a non-retryable
        one is recorded and re-raised (the same bad request would fail again).
        """
        candidates = await self._candidate_order(req, order)
        if not candidates:
            raise ProviderError("registry", "no LLM providers are loaded", retryable=False)
        last_error: ProviderError | None = None
        for name in candidates:
            provider = self._providers.get(name)
            if provider is None:
                continue
            attempt = replace(req, provider=name)
            model_id = self._attempt_model_id(req, name)
            started = time.perf_counter()
            try:
                result = await provider.complete(attempt)
            except ProviderError as exc:
                await self._report_failure(model_id, str(exc))
                if exc.retryable:
                    log.warning("completion failed on %s (retryable): %s", name, exc)
                    last_error = exc
                    continue
                raise
            except Exception as exc:  # pragma: no cover - defensive
                await self._report_failure(model_id, str(exc))
                raise
            await self._drain_downgrades(provider, model_id)
            await self._report_success(model_id, (time.perf_counter() - started) * 1000.0)
            return result
        # Every provider failed retryably: try other MODELS (routing-aware)
        # before giving up — one overloaded endpoint must not kill the task.
        attempted: set[str] = {self._attempt_model_id(req, name) for name in candidates}
        attempted.add(req.model or "")
        if self._model_fallback is not None:
            for alt_model in await self._fallback_models(req, attempted):
                alt_provider = alt_model.partition("/")[0]
                provider = self._providers.get(alt_provider)
                if provider is None:
                    continue
                attempt = replace(req, provider=alt_provider, model=alt_model)
                model_id = alt_model
                started = time.perf_counter()
                try:
                    result = await provider.complete(attempt)
                except ProviderError as exc:
                    await self._report_failure(model_id, str(exc))
                    last_error = exc
                    if not exc.retryable:
                        # One alternative refusing the request must not kill the
                        # turn while other candidates remain.
                        log.warning(
                            "fallback model %s refused the request: %s", alt_model, exc
                        )
                    continue
                await self._drain_downgrades(provider, model_id)
                await self._report_success(model_id, (time.perf_counter() - started) * 1000.0)
                log.info("completion served by fallback model %s", alt_model)
                return result
        if last_error is not None:
            raise last_error
        raise ProviderError("registry", "no provider could serve the request", retryable=True)

    async def stream(
        self, req: CompletionRequest, order: list[str] | None = None
    ) -> AsyncIterator[CompletionChunk]:
        """Stream with fallback *before* the first chunk is emitted.

        Once a provider has produced output the stream is committed: swapping
        providers mid-stream would silently truncate the answer. Errors raised
        before the first chunk behave exactly like ``complete``.
        """
        candidates = await self._candidate_order(req, order)
        if not candidates:
            raise ProviderError("registry", "no LLM providers are loaded", retryable=False)
        last_error: ProviderError | None = None
        for name in candidates:
            provider = self._providers.get(name)
            if provider is None:
                continue
            attempt = replace(req, provider=name)
            model_id = self._attempt_model_id(req, name)
            started = time.perf_counter()
            chunks = provider.stream(attempt)
            try:
                first = await chunks.__anext__()
            except StopAsyncIteration:
                await chunks.aclose()
                return
            except ProviderError as exc:
                await chunks.aclose()
                await self._report_failure(model_id, str(exc))
                if exc.retryable:
                    log.warning("stream failed on %s (retryable): %s", name, exc)
                    last_error = exc
                    continue
                raise
            except Exception as exc:  # pragma: no cover - defensive
                await chunks.aclose()
                await self._report_failure(model_id, str(exc))
                raise
            # Committed to this provider from here on.
            await self._drain_downgrades(provider, model_id)
            try:
                yield first
                async for chunk in chunks:
                    yield chunk
                await self._report_success(model_id, (time.perf_counter() - started) * 1000.0)
                return
            except ProviderError as exc:
                await self._report_failure(model_id, str(exc))
                raise
            finally:
                await chunks.aclose()
        # Nothing emitted yet: fall back to other MODELS (routing-aware).
        attempted: set[str] = {self._attempt_model_id(req, name) for name in candidates}
        attempted.add(req.model or "")
        if self._model_fallback is not None:
            for alt_model in await self._fallback_models(req, attempted):
                alt_provider = alt_model.partition("/")[0]
                provider = self._providers.get(alt_provider)
                if provider is None:
                    continue
                attempt = replace(req, provider=alt_provider, model=alt_model)
                model_id = alt_model
                started = time.perf_counter()
                chunks = provider.stream(attempt)
                try:
                    first = await chunks.__anext__()
                except StopAsyncIteration:
                    await chunks.aclose()
                    return
                except ProviderError as exc:
                    await chunks.aclose()
                    await self._report_failure(model_id, str(exc))
                    last_error = exc
                    if not exc.retryable:
                        log.warning(
                            "fallback model %s refused the stream: %s", alt_model, exc
                        )
                    continue
                except Exception as exc:  # pragma: no cover - defensive
                    await chunks.aclose()
                    await self._report_failure(model_id, str(exc))
                    raise
                await self._drain_downgrades(provider, model_id)
                log.info("stream served by fallback model %s", alt_model)
                try:
                    yield first
                    async for chunk in chunks:
                        yield chunk
                    await self._report_success(model_id, (time.perf_counter() - started) * 1000.0)
                    return
                except ProviderError as exc:
                    await self._report_failure(model_id, str(exc))
                    raise
                finally:
                    await chunks.aclose()
        if last_error is not None:
            raise last_error
        raise ProviderError("registry", "no provider could stream the request", retryable=True)

    async def _candidate_order(
        self, req: CompletionRequest, order: list[str] | None = None
    ) -> list[str]:
        """Order of preference: req.provider, explicit order, remaining healthy
        providers, then everything else we hold (last resort)."""
        names: list[str] = []
        if req.provider:
            names.append(req.provider)
        for name in order or []:
            if name and name in self._providers and name not in names:
                names.append(name)
        for name in await self.healthy_providers():
            if name not in names:
                names.append(name)
        for name in self._providers:
            if name not in names:
                names.append(name)
        return [name for name in names if name in self._providers]

    async def healthy_providers(self) -> list[str]:
        """Providers whose row is not `down`, falling back to all loaded ones."""
        rows = await self.db.fetch_all(
            "SELECT name FROM providers WHERE status NOT IN ('down') ORDER BY name"
        )
        held = [row["name"] for row in rows if row["name"] in self._providers]
        return held or list(self._providers)

    # ------------------------------------------------------- model tracking
    async def _report_failure(self, model_id: str, error: str) -> None:
        """Bump failure_count; degrade then down. Never the latency EMA —
        that is routing's job."""
        await self.db.execute(
            """
            UPDATE models
               SET failure_count = failure_count + 1,
                   status = CASE
                       WHEN failure_count + 1 >= ? THEN 'down'
                       WHEN status = 'healthy' THEN 'degraded'
                       ELSE status
                   END
             WHERE id = ?
            """,
            (_FAILURE_THRESHOLD, model_id),
        )

    async def _report_success(self, model_id: str, latency_ms: float) -> None:
        await self.db.execute(
            "UPDATE models SET failure_count = 0, status = 'healthy' WHERE id = ?",
            (model_id,),
        )

    async def model_status(self, model_id: str) -> dict | None:
        return await self.db.fetch_one("SELECT * FROM models WHERE id = ?", (model_id,))


def _env_flag(name: str) -> bool:
    value = os.environ.get(name)
    if value is None:
        return False
    return value.strip().lower() not in _FALSEY


def _now() -> str:
    return now_iso()


async def build_provider_registry(
    db: Database, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> ProviderRegistry:
    """Construct + load a registry. The single entry point used by api/."""
    registry = ProviderRegistry(db, settings, transport=transport)
    await registry.load()
    return registry


__all__ = [
    "ProviderRegistry",
    "SEED_PROVIDERS",
    "build_provider_registry",
]