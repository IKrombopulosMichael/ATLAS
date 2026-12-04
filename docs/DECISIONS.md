# ATLAS — Architecture Decisions (ADR-lite)

## D1 — Rebuild, don't reconstruct
Nothing of the old source or DB survived; 5 files + a test-name map did. Rebuilding
against a frozen contract is strictly more honest than re-deriving an unknown API.
**Date:** 2026-12-03.

## D2 — Stack spine retained, weaknesses replaced
- **Backend:** Python 3.14, FastAPI, Pydantic v2, SQLite (WAL, FTS5) via aiosqlite, httpx, uvicorn. Streamed chat over WebSocket; REST for CRUD/ops.
- **Frontend:** React + TypeScript + Vite + Tailwind v4, custom ATLAS design system (no template kit).
- **Kept from old stack:** FastAPI/SQLite/Vite — proven on this machine.
- **Dropped/changed:** litellm dependency (heavy; discovery reimplemented against
  provider `/models` endpoints + a small bundled catalog), fixed 3-round AgentExecutor
  cap (replaced by orchestrator with task DAG, no round cap, cancellation), no
  permission system (replaced by 4-tier permissions + audit log), provider-agnostic
  identity preserved (ATLAS does not depend on Hermes).

## D3 — Provider model
All traffic through a common `LLMProvider` protocol. `OpenAICompatibleProvider`
covers NVIDIA NIM / Nous / OpenRouter / Ollama / any OAI endpoint; `AnthropicProvider`
is a separate adapter. Model catalog is **discovered dynamically** (`GET /v1/models`
where supported) with a bundled fallback catalog; no hardcoded model names in logic.

## D4 — Memory model (from FOUNDATIONS.md)
Five categories: working / episodic / semantic / procedural / project. Every stored
claim carries `epistemic_status` (fact | verified | source_attributed | user_provided |
inference | hypothesis | speculation | unknown) + source + timestamp. Claims can be
superseded, never silently overwritten. Evidence table links claims to sources.
Retrieval = FTS5 first (embeddings are P2, only if needed).

## D5 — Tools & permissions
Every tool declares JSON-schema input + permission tier:
`auto` (read-only, runs freely) → `workspace` (reversible, inside project dir) →
`sensitive` (requires explicit approval, previewed first) → `denied`. All executions
audited (actor, args hash, result, duration). No unrestricted shell: shell tool is
a permissioned tool with an allowlist, not a backdoor.

## D6 — Orchestration
Orchestrator decomposes objectives into a task DAG. Independent tasks run in
parallel with **explicit file/artifact ownership** to prevent write conflicts;
dependent tasks sequence; verification tasks re-check results with a different model
than the implementer when useful. Agents are LLM loops bound to tools + a routed
model; "agent says done" is never proof — outcomes are verified.

## D7 — Hermes is replaceable
Hermes integrates as an adapter tool behind the same tool protocol. ATLAS runs
identically without it. The Hermes installation itself is never modified.

## D8 — Runtime capability learning + model-level fallback
Live integration against NVIDIA NIM proved two things mocks could not:
endpoints reject parameter COMBINATIONS (`tools` + `tool_choice` +
`stream_options` together → HTTP 400) and endpoints go transiently overloaded
(503). Response, both inside the provider layer:
* on HTTP 400 the provider drops ONE optional feature at a time
  (`stream_options` → `tools` → `reasoning_effort`) and retries; the rejection
  is persisted into `models` (`supports_tools=0`, `extra.rejected_features`) so
  routing never asks that model for the rejected feature again;
* on a retryable failure the registry falls back across providers, then asks
  the router for alternative MODELS (`set_model_fallback`, wired in bootstrap).
  One candidate refusing (404) is logged and skipped — it never kills the turn
  while other candidates remain.
Chat withholds tool schemas from any model whose learned capability is false.

## D9 — Identity memory planted at bootstrap
First boot stores the FOUNDATIONS §1 identity as a `project`/`identity`-tagged,
`user_provided` memory (correctable through the memory UI). Without it, models
answered "as the physics ATLAS detector" — the environment must know itself.

## D10 — Anthropic is manual-only
Standing user preference encoded structurally: the seed row is opt-in-gated
(`ATLAS_ANTHROPIC_ENABLED=true`), so an API key alone never puts Anthropic into
automatic routing or fallback. Explicit `POST /api/providers` still adds it.

## D11 — Model pinning outranks weak signals
`routing.preferred_models` (settings) / `RouteRequest.preferred_models` carry a
20-point weight — enough to beat recency and unknown-health, not enough to beat
a hard filter (`status=down`, capability mismatch). A user pin is an explicit
instruction; recency only breaks genuine ties.

## D12 — What we tried and removed
A per-turn preflight probe (`max_tokens=1` completion to verify a model can
converse) was implemented and REMOVED: good models legitimately emit nothing
with a 1-token budget, so it false-rejected them and burned rate limit. Its two
jobs are covered properly by the non-chat-family filter (guard/embed/ASR/TTS
families never routed for chat) and the fallback chain. Recorded so it is not
re-invented.