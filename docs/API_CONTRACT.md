# ATLAS API Contract (frontend ↔ backend)

Base URL: `http://localhost:8000` · WebSocket: `ws://localhost:8000/ws`
All bodies are JSON. Timestamps are ISO-8601 UTC.

## REST

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | `{status, version, providers, models_count}` |
| GET | `/api/providers` | provider list with health status |
| POST | `/api/providers` | add provider `{name, kind, base_url, key_env}` |
| POST | `/api/providers/{name}/check` | run health check, returns `ProviderStatus` |
| GET | `/api/models?provider=&status=&q=` | registry rows (`ModelInfo`) |
| POST | `/api/models/discover` | run discovery across providers; returns counts |
| POST | `/api/route/explain` | `RouteRequest` → `RouteDecision` + why |
| GET/POST | `/api/conversations` | list / create |
| GET/DELETE | `/api/conversations/{id}` | fetch (with messages) / delete |
| PATCH | `/api/conversations/{id}` | rename/pin `{title?, pinned?}` |
| GET | `/api/conversations/{id}/messages` | message history |
| POST | `/api/chat` | non-streaming chat `{conversation_id?, content, attachments?}` → assistant message |
| POST | `/api/tasks` | create task directly (`TaskSpec` minus status fields) |
| POST | `/api/objectives` | `{objective, context?}` → `{root_task_id}` (orchestrator decomposes) |
| GET | `/api/tasks?status=` | task list |
| GET | `/api/tasks/{id}` | task detail |
| POST | `/api/tasks/{id}/cancel` | cancel running/queued task |
| GET | `/api/agents` | agent activity |
| GET | `/api/memories?category=&status=&q=&limit=` | memory list |
| POST | `/api/memories` | create memory (`MemoryItem` minus id/timestamps) |
| PATCH | `/api/memories/{id}` | edit fields |
| DELETE | `/api/memories/{id}` | soft delete |
| GET | `/api/evidence?memory_id=` | evidence links |
| GET | `/api/tools` | registered tools with permission tiers |
| PATCH | `/api/tools/{name}` | set permission `{permission}` |
| GET | `/api/audit?limit=&tool=&actor=` | execution audit log |
| GET | `/api/approvals` | pending sensitive-op approvals |
| POST | `/api/approvals/{id}/resolve` | `{approved: bool}` |
| GET | `/api/settings` | settings map |
| PATCH | `/api/settings` | merge settings |
| GET | `/api/system/inspect` | self-inspection: modules, versions, provider health |

## WebSocket `/ws/chat/{conversation_id}`

Client → server frames:
```json
{"type": "message", "content": "...", "attachments": []}
{"type": "cancel"}
{"type": "approve", "approval_id": "...", "approved": true}
```

Server → client frames:
```json
{"type": "start", "model": "provider/model", "message_id": "..."}
{"type": "delta", "text": "..."}
{"type": "reasoning", "text": "..."}
{"type": "tool_call", "tool": "fs.read", "arguments": {...}, "permission": "auto"}
{"type": "tool_result", "tool": "fs.read", "ok": true, "summary": "..."}
{"type": "approval_required", "approval_id": "...", "tool": "...", "preview": "..."}
{"type": "task_update", "task": {TaskSpec}}
{"type": "usage", "usage": {"input_tokens": 0, "output_tokens": 0}}
{"type": "done", "message_id": "...", "finish_reason": "stop"}
{"type": "error", "error": "..."}
```

## Conventions
- Unknown route → 404 `{detail}`. Validation error → 422 with Pydantic detail.
- Internal errors → 500 `{detail}` (never leak secrets/credentials in errors).
- Frontend consumes `docs/API_CONTRACT.md`; backend `api/` implements exactly this.