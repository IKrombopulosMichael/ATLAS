/* ==========================================================================
   ATLAS typed API client — every REST route in docs/API_CONTRACT.md plus the
   WebSocket client for /ws/chat/{conversation_id} with reconnect + backoff.
   ========================================================================== */

import type {
  AgentActivity,
  Approval,
  AuditEntry,
  ClientFrame,
  Conversation,
  DiscoverResult,
  EvidenceLink,
  Health,
  MemoryDraft,
  MemoryItem,
  EpistemicStatus,
  ModelInfo,
  ObjectiveSubmit,
  PermissionTier,
  ProviderCheckResult,
  ProviderCreate,
  ProviderInfo,
  RouteDecision,
  RouteRequest,
  ServerFrame,
  SettingsMap,
  StoredMessage,
  SystemInspect,
  TaskDraft,
  TaskSpec,
  ToolSpecJson,
} from "./types";
import { ApiError } from "./types";

/** Same-origin prefix. In dev the Vite proxy forwards /api → 127.0.0.1:8000. */
export const API_BASE = "/api";

const DEFAULT_TIMEOUT_MS = 12_000;

function normalizeDetail(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    // Pydantic 422 detail: [{loc, msg, type}, ...]
    return detail
      .map((d) => {
        if (d && typeof d === "object") {
          const loc = Array.isArray((d as { loc?: unknown }).loc)
            ? ((d as { loc: unknown[] }).loc.join(".") as string)
            : "";
          const msg = String((d as { msg?: unknown }).msg ?? "");
          return loc ? `${loc}: ${msg}` : msg;
        }
        return String(d);
      })
      .filter(Boolean)
      .join("; ") || fallback;
  }
  if (detail && typeof detail === "object") {
    const msg = (detail as { msg?: unknown }).msg;
    if (typeof msg === "string") return msg;
  }
  return fallback;
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  timeoutMs = DEFAULT_TIMEOUT_MS,
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_BASE}${path}`, {
      ...init,
      signal: controller.signal,
      headers: {
        Accept: "application/json",
        ...(init.body ? { "Content-Type": "application/json" } : {}),
        ...(init.headers ?? {}),
      },
    });
    if (res.status === 204) return undefined as T;
    const text = await res.text();
    let body: unknown = null;
    if (text) {
      try {
        body = JSON.parse(text);
      } catch {
        body = text;
      }
    }
    if (!res.ok) {
      const detail =
        body && typeof body === "object"
          ? normalizeDetail((body as { detail?: unknown }).detail, res.statusText)
          : typeof body === "string" && body
            ? body
            : res.statusText || `HTTP ${res.status}`;
      throw new ApiError(res.status, detail || `HTTP ${res.status}`);
    }
    return body as T;
  } catch (e) {
    if (e instanceof ApiError) throw e;
    if (e instanceof DOMException && e.name === "AbortError") {
      throw new ApiError(0, `Request timed out after ${timeoutMs}ms`);
    }
    throw new ApiError(
      0,
      `Cannot reach ATLAS backend at ${API_BASE} — ${(e as Error)?.message ?? "network error"}`,
    );
  } finally {
    clearTimeout(timer);
  }
}

function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const parts: string[] = [];
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    parts.push(`${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`);
  }
  return parts.length ? `?${parts.join("&")}` : "";
}

/* ------------------------------------------------------------------ REST */

export const api = {
  /* system */
  health: () => request<Health>("/health"),

  systemInspect: () => request<SystemInspect>("/system/inspect"),

  /* providers */
  providers: () => request<ProviderInfo[]>("/providers"),

  addProvider: (body: ProviderCreate) =>
    request<ProviderInfo>("/providers", { method: "POST", body: JSON.stringify(body) }),

  checkProvider: (name: string) =>
    request<ProviderCheckResult>(`/providers/${encodeURIComponent(name)}/check`, {
      method: "POST",
    }),

  /* models */
  models: (params: { provider?: string; status?: string; q?: string } = {}) =>
    request<ModelInfo[]>(`/models${qs(params)}`),

  discoverModels: () =>
    request<DiscoverResult>("/models/discover", { method: "POST" }),

  /* routing */
  routeExplain: (req: RouteRequest) =>
    request<RouteDecision>("/route/explain", { method: "POST", body: JSON.stringify(req) }),

  /* conversations */
  listConversations: () => request<Conversation[]>("/conversations"),

  createConversation: (title?: string) =>
    request<Conversation>("/conversations", {
      method: "POST",
      body: JSON.stringify(title ? { title } : {}),
    }),

  getConversation: (id: string) =>
    request<Conversation>(`/conversations/${encodeURIComponent(id)}`),

  deleteConversation: (id: string) =>
    request<void>(`/conversations/${encodeURIComponent(id)}`, { method: "DELETE" }),

  updateConversation: (id: string, patch: { title?: string; pinned?: boolean }) =>
    request<Conversation>(`/conversations/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),

  listMessages: (id: string) =>
    request<StoredMessage[]>(`/conversations/${encodeURIComponent(id)}/messages`),

  /** Non-streaming chat fallback (used when the WebSocket is unavailable). */
  chatPost: (body: { conversation_id?: string; content: string; attachments?: unknown[] }) =>
    request<StoredMessage>("/chat", { method: "POST", body: JSON.stringify(body) }),

  /* tasks / agents */
  createTask: (spec: TaskDraft) =>
    request<TaskSpec>("/tasks", { method: "POST", body: JSON.stringify(spec) }),

  submitObjective: (body: ObjectiveSubmit) =>
    request<{ root_task_id: string }>("/objectives", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  listTasks: (params: { status?: string } = {}) =>
    request<TaskSpec[]>(`/tasks${qs(params)}`),

  getTask: (id: string) =>
    request<TaskSpec>(`/tasks/${encodeURIComponent(id)}`),

  cancelTask: (id: string) =>
    request<{ ok?: boolean } | void>(`/tasks/${encodeURIComponent(id)}/cancel`, {
      method: "POST",
    }),

  listAgents: () => request<AgentActivity[]>("/agents"),

  /* memory */
  listMemories: (
    params: { category?: string; status?: EpistemicStatus; q?: string; limit?: number } = {},
  ) => request<MemoryItem[]>(`/memories${qs(params)}`),

  createMemory: (body: MemoryDraft) =>
    request<MemoryItem>("/memories", { method: "POST", body: JSON.stringify(body) }),

  updateMemory: (id: string, patch: Partial<MemoryDraft>) =>
    request<MemoryItem>(`/memories/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),

  deleteMemory: (id: string) =>
    request<void>(`/memories/${encodeURIComponent(id)}`, { method: "DELETE" }),

  listEvidence: (memoryId?: string) =>
    request<EvidenceLink[]>(`/evidence${qs({ memory_id: memoryId })}`),

  /* tools & audit */
  listTools: () => request<ToolSpecJson[]>("/tools"),

  setToolPermission: (name: string, permission: PermissionTier) =>
    request<ToolSpecJson>(`/tools/${encodeURIComponent(name)}`, {
      method: "PATCH",
      body: JSON.stringify({ permission }),
    }),

  listAudit: (params: { limit?: number; tool?: string; actor?: string } = {}) =>
    request<AuditEntry[]>(`/audit${qs(params)}`),

  /* approvals */
  listApprovals: () => request<Approval[]>("/approvals"),

  resolveApproval: (id: string, approved: boolean) =>
    request<{ ok?: boolean } | void>(`/approvals/${encodeURIComponent(id)}/resolve`, {
      method: "POST",
      body: JSON.stringify({ approved }),
    }),

  /* settings */
  getSettings: () => request<SettingsMap>("/settings"),

  patchSettings: (body: SettingsMap) =>
    request<SettingsMap>("/settings", { method: "PATCH", body: JSON.stringify(body) }),
};

/** Quick reachability probe used by the shell banner + dev-mock offer. */
export async function pingBackend(): Promise<boolean> {
  try {
    await api.health();
    return true;
  } catch {
    return false;
  }
}

/* ------------------------------------------------------------ WebSocket */

export type SocketState = "idle" | "connecting" | "open" | "reconnecting" | "closed";

const BACKOFF_SCHEDULE = [500, 1000, 2000, 4000, 8000, 15000];

function wsUrl(conversationId: string): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws/chat/${encodeURIComponent(conversationId)}`;
}

/**
 * One chat WebSocket per conversation.
 * - Frames are parsed into the discriminated ServerFrame union.
 * - Outbound frames sent before open are queued and flushed on open.
 * - Unexpected close → exponential backoff reconnect (caps at 15s).
 */
export class ChatSocket {
  state: SocketState = "idle";
  /** True once the socket has opened at least once (REST-fallback probe reads this). */
  everOpened = false;
  private ws: WebSocket | null = null;
  private outbound: ClientFrame[] = [];
  private retries = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private closed = false;

  constructor(
    private readonly conversationId: string,
    private readonly onFrame: (frame: ServerFrame) => void,
    private readonly onState?: (state: SocketState) => void,
  ) {}

  private setState(s: SocketState) {
    this.state = s;
    this.onState?.(s);
  }

  connect() {
    if (this.closed) return;
    this.setState("connecting");
    let ws: WebSocket;
    try {
      ws = new WebSocket(wsUrl(this.conversationId));
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.ws = ws;

    ws.onopen = () => {
      this.retries = 0;
      this.everOpened = true;
      this.setState("open");
      const queued = this.outbound;
      this.outbound = [];
      for (const frame of queued) {
        try {
          ws.send(JSON.stringify(frame));
        } catch {
          /* frame dropped with a closed socket — stream will surface as error */
        }
      }
    };

    ws.onmessage = (ev: MessageEvent) => {
      let parsed: unknown;
      try {
        parsed = JSON.parse(String(ev.data));
      } catch {
        return;
      }
      const frame: ServerFrame =
        parsed && typeof parsed === "object" && typeof (parsed as { type?: unknown }).type === "string"
          ? (parsed as ServerFrame)
          : { type: "unknown", raw: parsed };
      this.onFrame(frame);
    };

    ws.onerror = () => {
      /* close event follows; nothing to do here */
    };

    ws.onclose = () => {
      this.ws = null;
      if (this.closed) return;
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect() {
    this.setState("reconnecting");
    const delay = BACKOFF_SCHEDULE[Math.min(this.retries, BACKOFF_SCHEDULE.length - 1)];
    this.retries += 1;
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      if (!this.closed) this.connect();
    }, delay);
  }

  send(frame: ClientFrame) {
    if (this.closed) return;
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(frame));
    } else {
      this.outbound.push(frame);
    }
  }

  close() {
    this.closed = true;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    if (this.ws) {
      this.ws.onclose = null;
      try {
        this.ws.close();
      } catch {
        /* already closed */
      }
      this.ws = null;
    }
    this.setState("closed");
  }
}