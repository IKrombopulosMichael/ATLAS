# ATLAS — Personal AI Environment

ATLAS is an independent personal AI environment: persistent identity, long-term
memory, dynamic model orchestration, multi-agent coordination, permissioned tool
execution and a professional interface. Models are capabilities ATLAS *uses* —
never the owner of its identity.

Rebuilt from scratch on 2026-12-03 after the original implementation was lost in
a PC reset. See `DISCOVERY_REPORT.md` (what survived) and `docs/DECISIONS.md`
(every architectural decision with rationale).

## Quick start

```bat
Start ATLAS.bat        :: backend (127.0.0.1:8000) + frontend (localhost:5173)
```

Or manually:

```bash
# backend (from repo root)
PYTHONPATH=backend .venv/Scripts/python.exe -m uvicorn atlas.api.main:app --port 8000

# frontend
cd frontend && npm run dev
```

First boot discovers providers from `.env` (copy `.env.example`), seeds the model
registry, and plants the identity memory. Without any providers configured,
ATLAS still boots — the UI shows honest provider-empty states.

## What actually works today (verified against live APIs)

| Capability | Status | Evidence |
|---|---|---|
| Conversation persistence + history | Live | SQLite (`data/atlas.db`), conversations/messages tables |
| Provider layer (OpenAI-compatible + Anthropic) | Live | NVIDIA NIM + Anthropic discovered and health-checked over the real endpoints |
| Model discovery + registry | Live | 31 chat-capable rows discovered from NVIDIA `/models` on boot |
| Dynamic routing with explanations | Live | `POST /api/route/explain` returns the pick + full scoring breakdown |
| Streaming chat (REST + WebSocket) | Live | WS frame vocabulary per `docs/API_CONTRACT.md` |
| Persistent memory (5 categories, FTS5, epistemic status, evidence, supersede) | Live | Identity memory plants itself on first boot; every claim carries status+source |
| Tools with 4-tier permissions + audit log | Live | fs.read/list/search/write, shell.exec (denylist + approval), web.fetch, code.run_python |
| Adaptive 400 degradation + capability learning | Live | Endpoints rejecting `tools`/`stream_options` are re-tried without them, then permanently marked in the registry |
| Model-level fallback on overload | Live | 503 → next routed model; 404 candidates refused and skipped; never kills the turn |
| Agent loop + orchestrator (decomposition, waves, path-ownership, cancel, verification) | Tested | 250 pytest tests incl. parallel-wave proof and cancellation |

## What is deliberately NOT done

- **NIM tool-calling is spotty**: several NVIDIA chat endpoints reject tool
  schemas (`HTTP 400` on `tools+tool_choice+stream_options`). ATLAS learns each
  rejection and degrades honestly instead of pretending. Pin a tool-capable
  model via `PATCH /api/settings {"routing": {"preferred_models": [...]}}`.
- **Anthropic is manual-only** (standing preference): it never enters automatic
  routing/fallback unless `ATLAS_ANTHROPIC_ENABLED=true` or you add it
  deliberately via `POST /api/providers`.
- **No Hermes dependency**: ATLAS runs identically without it. The Hermes
  adapter is a P1 item, behind the same tool protocol.
- **Embeddings/RAG is P2**: retrieval is FTS5 today, which is honest and fast
  for a personal corpus.

## Architecture in one paragraph

```
frontend/  React + TS + Vite + Tailwind — panels per docs/API_CONTRACT.md
backend/atlas/
  contracts.py   frozen shared types (the integration seam)
  core/          config, SQLite layer (WAL + FTS5), logging, schema.sql
  providers/     registry + OpenAI-compatible & Anthropic adapters,
                 discovery, health, fallback, capability learning
  routing/       scoring engine (health/latency/context/failure/recency/
                 preferences/task affinity), escalation, explain()
  tools/         validating registry, permission tiers, audit_log, builtins
  memory/        5-category store, epistemic status, evidence, context_for
  agents/        AgentLoop (no round cap) + OrchestratorImpl (DAG waves)
  api/           REST + WS surface, bootstrap wiring, chat engine
```

## Testing

```bash
.venv/Scripts/python.exe -m pytest tests/ -q    # 250 passed
```

Suites cover: provider adapters (mocked transport), degradation ladder,
capability learning, model fallback, routing scoring/no-hardcoding, memory
CRUD/FTS/supersede/context-budget, tools permissions/traversal/denylist/audit,
agent loop/orchestrator (parallelism, cancellation, verification exclusion),
API surface (lifespan, WS frames, approvals, secret scrubbing), and bootstrap
identity seeding.

## Security posture

- API keys live in `.env` only; rows reference env var NAMES; keys never enter
  the DB, logs, error strings or API responses (asserted by tests).
- Tool permissions: `auto` → `workspace` → `sensitive` (preview + approval,
  timeout = deny) → `denied`. Shell denylist is checked BEFORE approval.
- Every tool execution writes an audit row (args + sha256, actor, status,
  duration) — including denials.
- Errors reaching clients pass through `scrub_secrets`.

## License

Recommended: **MIT** (not yet published; no commit or push without owner
approval).