# ATLAS — Discovery Report

Date: 2026-12-03 | Investigator: Hermes Agent (lead architect role)

## 1. Where things actually are

| Mission doc says | Reality |
|---|---|
| `D:\AI-Workstation\Projects\ATLAS` (primary workspace) | **Did not exist** (`Projects\` was empty) — created fresh this session |
| Legacy project | **`D:/ATLAS`** — the actual remnant of the pre-reset project |

Full copy of the legacy remnant preserved at
`D:/AI-Workstation/Backups/ATLAS-legacy-20261203-2150` and (docs-only copy) in
`docs/legacy-reference/` of this repo.

## 2. What survived the PC reset

Surviving artifacts in `D:/ATLAS`:

| File | Value |
|---|---|
| `ATLAS_FOUNDATIONS.md` | **High** — the original foundational spec (identity, epistemology, memory model, autonomy, safety, evolution). 8 KB, intact. |
| `requirements.txt` | Medium — pins of the old stack: fastapi 0.162.3, pydantic 2.14.3, httpx 0.28.1, uvicorn, websockets 17.4, pytest 9.2.0, pyyaml, python-dotenv, anyio. |
| `Start ATLAS.bat` | Medium — old launch contract: uvicorn `app.main:app --reload` + Vite frontend on :5173. |
| `inspect_db.py` | Medium — proves old DB schema anchor: `home/memory/atlas.db`, tables `conversations`, `messages`, `legacy_messages`. |
| `run_provider_discovery.py` | Medium — old discovery API shape: `app.discovery.provider_service.discover()` → report dict; sources e.g. `litellm_provider_directory`. |
| `.pytest_cache/` | **High** — `nodeids` lists the old test suite by name; the only surviving map of the lost architecture. |
| `.env` | Low — only `OPENROUTER_API_KEY` (value untouched, never printed). |
| `.venv/` | **Dead** — points to Python 3.13.17 under `C:\Users\mouad\...` (a different user profile). Unusable. |

**Lost with the reset:** the entire application source (reported 34 modules / 135
definitions / 58 dependencies), the SQLite database, and the frontend.

## 3. Architecture recovered from the old test suite (`nodeids`)

The old system consisted of (test file → reconstructed subsystem):

- `test_bootstrap` — a bootstrap that initializes all subsystems.
- `test_agent` — AgentExecutor + `ToolRegistry` with **strict argument validation** ("rejects unexpected arguments").
- `test_code_search`, `test_architecture_analyzer` — first-party code tools with sensitive-path exclusion.
- `test_context` — context builder assembling identity + relevant memory + knowledge (retrieval, not full history dump).
- `test_discovery_*` (engine/registry/service/storage) — pluggable discovery *sources* producing a model registry; sources included `litellm_provider_directory` and a HuggingFace source.
- `test_knowledge`, `test_evidence`, `test_evaluation` — an **epistemic core**: typed claims, evidence linking claims to sources, and evaluations with quality levels + mandatory rationale (matching FOUNDATIONS.md §2).
- `test_memory` — conversations/messages CRUD, rename, delete, default titles.

Old AgentExecutor constraint: **max 3 rounds × 3 tool calls per round** — recorded as historical, not carried forward.

## 4. Decision: full rebuild (documented in DECISIONS.md)

Rationale: <5% of the implementation survived and none of the survivors are code.
The foundations document + test-name map + old dependency pins provide enough
specification to rebuild cleanly; reimplementing 34 unknown modules to match an
unknown internal API would be guesswork. The old stack spine (FastAPI + SQLite +
React/Vite) demonstrably worked and is retained; everything the mission calls weak
(the 3-round cap, no dynamic routing, no permissions/audit, no handoffs) is
rebuilt properly.

## 5. Environment (verified this session)

- Python: fresh venv at `D:/AI-Workstation/Projects/ATLAS/.venv` (3.14, pip 26.2.2, network to PyPI = 200).
- Installed & import-verified: fastapi 0.165.1, pydantic 2.14.4, httpx, uvicorn, aiosqlite, pytest, pytest-asyncio, pyyaml, python-dotenv, websockets.
- Node v26.12.1 / npm 12.2.2 / git 2.56.1 available. Disk: 1.4 TB free on D:.
- Free providers available to ATLAS: NVIDIA NIM (step-5-preview 1M ctx, kimi-k3.1-pro, glm-5.3-flash), Nous Portal (billing broken — free models only), OpenRouter key in legacy `.env`, Anthropic (manual use only).