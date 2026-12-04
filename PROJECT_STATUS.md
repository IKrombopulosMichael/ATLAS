# ATLAS — Project Status

Date: 2026-12-04 | Stage: P0 complete and live-verified; P1 partially started

## Delivered this cycle (all verified by running it)

**P0 — Working foundation**
- Application startup: `uvicorn atlas.api.main:app` (backend) + Vite dev server
  (frontend). Boots, migrates schema, discovers providers, seeds identity.
- Professional interface: full design system + chat + all product panels
  (frontend builds clean, `tsc --noEmit` passes, production build succeeds).
- Conversation system + persistence: SQLite, history, auto-titles, rename, pin.
- AI provider integration: OpenAI-compatible adapter (NVIDIA NIM verified live,
  31 chat-capable models discovered) + Anthropic adapter (health-checked live).
- Dynamic model selection: scoring engine with explainable decisions; user
  pinning (`preferred_models`), provider preferences, task affinities.
- Basic agent orchestration: AgentLoop (uncapped) + OrchestratorImpl (objective
  decomposition → DAG → parallel waves with path-ownership serialization,
  cancellation, independent verification routing).
- Real tool execution: validating registry with 4-tier permissions,
  preview+approval for sensitive ops, audit log; builtins fs/shell/web/python.
- Persistent memory: 5-category store, epistemic status on every claim,
  evidence links, supersede-not-overwrite, FTS5 retrieval, budgeted context.
- Permission management + execution history: audit_log on every execution
  including denials; approval registry with 120s-timeout-is-deny.
- **Runtime capability learning + model-level fallback** (found during live
  integration): HTTP-400 feature-degradation ladder persisted into the registry;
  retryable failures fall back across providers then models.

**Quality**
- 250 pytest tests passing (`pytest tests/ -q`), covering every subsystem
  including the mock-invisible live-only bugs found during integration.
- Frontend: TypeScript strict, clean build, all panels + streaming chat +
  approval prompts.

## Known limitations (honest list)

1. **NIM tool-calling coverage is uneven** — several endpoints reject tool
   schemas; ATLAS learns and degrades per-model rather than pretending.
2. **Hermes adapter not built** (P1) — ATLAS is fully independent of it.
3. **Embeddings/RAG not built** (P2) — FTS5 retrieval is the shipped mechanism.
4. **Attachments** — the composer carries metadata placeholders; no upload
   endpoint in the API contract yet.
5. **Voice / image generation / scheduled autonomy** — P2, untouched.

## Next concrete task (P1 start)
Build the Hermes adapter as a tool behind the tool protocol (delegate a
research or coding objective to Hermes, retrieve the result), then wire
conversation memory auto-summarization (episodic → semantic consolidation)
behind an explicit user toggle.

## Manual intervention needed
- None for development. Publishing to GitHub requires owner approval
  (nothing has been pushed; the local repo holds one initial commit).