/* ==========================================================================
   ATLAS frontend types — mirror of docs/API_CONTRACT.md and
   backend/atlas/contracts.py (frozen interface). Optional fields mark places
   where the contract allows a value to be absent.
   ========================================================================== */

/* ---------------------------------------------------------------- health */
export interface Health {
  status: string;
  version: string;
  providers: number;
  models_count: number;
}

/* ------------------------------------------------------------- providers */
export type ProviderKind = "openai_compatible" | "anthropic" | string;

/** GET /api/providers row. `key_env` is the env var NAME — never a key value. */
export interface ProviderInfo {
  name: string;
  kind: ProviderKind;
  base_url?: string | null;
  key_env?: string | null;
  status: string; // unknown | healthy | degraded | down
  detail?: string;
  latency_ms?: number | null;
  checked_at?: string | null;
  last_check_at?: string | null;
}

export interface ProviderCreate {
  name: string;
  kind: string;
  base_url: string;
  key_env: string;
}

export interface ProviderCheckResult {
  provider: string;
  status: string;
  latency_ms?: number | null;
  detail?: string;
  checked_at?: string;
}

/* ---------------------------------------------------------------- models */
export interface ModelInfo {
  id: string; // "<provider>/<model>"
  provider: string;
  display_name: string;
  context_length: number | null;
  modalities: string[];
  supports_tools: boolean;
  supports_vision: boolean;
  supports_reasoning: boolean;
  status: string; // unknown | healthy | degraded | down
  latency_ms_ema: number | null;
  failure_count: number;
  source: string; // discovery | config | catalog
  discovered_at: string;
  extra?: Record<string, unknown>;
}

export interface DiscoverResult {
  discovered?: number;
  updated?: number;
  providers?: number;
  [k: string]: unknown;
}

/* --------------------------------------------------------------- routing */
export interface RouteRequest {
  task_type?: string;
  complexity?: string;
  needs_tools?: boolean;
  needs_vision?: boolean;
  needs_reasoning?: boolean;
  context_estimate?: number;
  exclude?: string[];
  preferred_provider?: string | null;
  max_latency_ms?: number | null;
}

export interface RouteDecision {
  model: string;
  provider: string;
  reason: string;
  policy?: string;
  alternatives?: string[];
}

/* --------------------------------------------------------- conversations */
export interface Conversation {
  id: string;
  title: string;
  pinned: boolean;
  created_at?: string;
  updated_at?: string;
}

/** Row of the messages table (schema: messages). */
export interface StoredMessage {
  id: string;
  role: string; // system | user | assistant | tool
  content: string;
  name?: string | null;
  tool_calls?: ToolCallRecord[] | null;
  tool_call_id?: string | null;
  model?: string | null;
  provider?: string | null;
  reasoning?: string | null;
  tokens_in?: number;
  tokens_out?: number;
  latency_ms?: number | null;
  status?: string; // ok | error | cancelled
  error?: string | null;
  created_at?: string;
}

export interface ToolCallRecord {
  id: string;
  name: string;
  arguments: Record<string, unknown>;
}

/* ---------------------------------------------------------------- tasks */
export type TaskStatus =
  | "pending"
  | "running"
  | "blocked"
  | "done"
  | "failed"
  | "cancelled"
  | string;

export interface TaskSpec {
  id: string;
  title: string;
  objective: string;
  task_type: string;
  depends_on: string[];
  paths_owned: string[];
  inputs?: Record<string, unknown>;
  assigned_model?: string | null;
  priority?: number;
  status: TaskStatus;
  result?: Record<string, unknown> | null;
  error?: string | null;
  created_at: string;
  updated_at: string;
  started_at?: string | null;
  finished_at?: string | null;
}

export type TaskDraft = Omit<
  TaskSpec,
  "id" | "status" | "created_at" | "updated_at"
> & {
  id?: string;
  status?: TaskStatus;
};

export interface AgentActivity {
  id: string;
  agent_type: string;
  model?: string | null;
  status: string; // idle | running | done | failed
  current_task?: string | null;
  spawned_at?: string;
  finished_at?: string | null;
}

export interface ObjectiveSubmit {
  objective: string;
  context?: Record<string, unknown> | null;
}

/* --------------------------------------------------------------- memory */
export type MemoryCategory =
  | "working"
  | "episodic"
  | "semantic"
  | "procedural"
  | "project"
  | string;

export type EpistemicStatus =
  | "fact"
  | "verified"
  | "source_attributed"
  | "user_provided"
  | "inference"
  | "hypothesis"
  | "speculation"
  | "unknown"
  | string;

export interface MemoryItem {
  id: string;
  category: MemoryCategory;
  content: string;
  epistemic_status: EpistemicStatus;
  source?: string | null;
  confidence: number;
  tags: string[];
  created_at: string;
  updated_at: string;
  superseded_by?: string | null;
  deleted?: boolean;
  extra?: Record<string, unknown>;
}

export type MemoryDraft = Omit<MemoryItem, "id" | "created_at" | "updated_at">;

export interface EvidenceLink {
  id: string;
  memory_id: string;
  source_type: string; // url | file | conversation | tool_output | user
  source_ref: string;
  quote?: string | null;
  retrieved_at?: string;
}

/* ---------------------------------------------------------------- tools */
export type PermissionTier = "auto" | "workspace" | "sensitive" | "denied" | string;

export interface ToolSpecJson {
  name: string;
  description: string;
  input_schema: Record<string, unknown>;
  permission: PermissionTier;
  output_schema?: Record<string, unknown> | null;
  timeout_seconds?: number;
}

export interface AuditEntry {
  id: string;
  tool_name: string;
  arguments?: string | Record<string, unknown>;
  arguments_sha?: string | null;
  permission: string;
  actor: string;
  approved?: string | null; // auto | approved | denied
  status: string; // ok | error | denied | cancelled
  result?: string | null;
  error?: string | null;
  duration_ms: number | null;
  request_id?: string | null;
  created_at: string;
}

/* ------------------------------------------------------------ approvals */
export interface Approval {
  id: string;
  tool?: string;
  preview?: string;
  actor?: string;
  status?: string;
  created_at?: string;
  request_id?: string | null;
  [k: string]: unknown;
}

/* ------------------------------------------------------------- settings */
export type SettingsMap = Record<string, unknown>;

export interface SystemInspect {
  version?: string;
  modules?: unknown;
  providers?: unknown;
  [k: string]: unknown;
}

/* ------------------------------------------------------------ websocket */
/** Server → client frames on /ws/chat/{conversation_id}. */
export type ServerFrame =
  | { type: "start"; model: string; message_id: string }
  | { type: "delta"; text: string }
  | { type: "reasoning"; text: string }
  | {
      type: "tool_call";
      tool: string;
      arguments: Record<string, unknown>;
      permission?: string;
    }
  | { type: "tool_result"; tool: string; ok: boolean; summary?: string }
  | {
      type: "approval_required";
      approval_id: string;
      tool: string;
      preview?: string;
    }
  | { type: "task_update"; task: TaskSpec }
  | { type: "usage"; usage: { input_tokens: number; output_tokens: number } }
  | { type: "done"; message_id?: string; finish_reason?: string }
  | { type: "error"; error: string }
  // Forward-compat: frames with an unrecognized type arrive as "unknown".
  | { type: "unknown"; raw: unknown };

/** Client → server frames. */
export type ClientFrame =
  | { type: "message"; content: string; attachments?: unknown[] }
  | { type: "cancel" }
  | { type: "approve"; approval_id: string; approved: boolean };

/* ---------------------------------------------------- live stream (UI) */
export type ToolActivityStatus = "running" | "ok" | "error";

export interface StreamToolCall {
  /** Local sequence id for React keys. */
  key: string;
  tool: string;
  arguments: Record<string, unknown>;
  permission?: string;
  status: ToolActivityStatus;
  summary?: string;
  startedAt: number;
}

export interface StreamState {
  conversationId: string;
  messageId: string | null;
  model: string | null;
  text: string;
  reasoning: string;
  toolCalls: StreamToolCall[];
  approvals: Array<{
    approval_id: string;
    tool: string;
    preview?: string;
    resolved: "allowed" | "denied" | null;
  }>;
  tokensIn: number;
  tokensOut: number;
  status: "connecting" | "streaming" | "done" | "error" | "cancelled";
  error?: string;
  startedAt: number;
  /** True while the ws is mid-send (from send until first frame / done). */
  active: boolean;
}

export interface InspectorTask {
  task: TaskSpec;
  at: number;
}

export interface InspectorToolEvent {
  key: string;
  tool: string;
  ok: boolean | null;
  summary?: string;
  permission?: string;
  at: number;
}

/** ApiError carries the REST status + normalized detail. */
export class ApiError extends Error {
  status: number;
  detail: string;
  constructor(status: number, detail: string) {
    super(`ATLAS API ${status}: ${detail}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export function isNotFound(e: unknown): e is ApiError {
  return e instanceof ApiError && e.status === 404;
}