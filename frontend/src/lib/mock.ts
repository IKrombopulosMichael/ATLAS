/* ==========================================================================
   DEV MOCK DATA — NOT PRODUCT FUNCTIONALITY.
   Used only when the ATLAS backend is genuinely unreachable AND the user
   explicitly opts in ("Load demo data"). Every panel that renders this data
   must show the persistent DEV MOCK ribbon.
   ========================================================================== */

import type {
  AgentActivity,
  AuditEntry,
  Conversation,
  EvidenceLink,
  Health,
  MemoryItem,
  ModelInfo,
  ProviderInfo,
  ServerFrame,
  SettingsMap,
  StoredMessage,
  SystemInspect,
  TaskSpec,
  ToolSpecJson,
} from "./types";

const now = () => new Date().toISOString().replace("T", " ").slice(0, 19);

/* ------------------------------------------------------------- conversations */

export const demoConversations: Conversation[] = [
  {
    id: "demo-c1",
    title: "ATLAS architecture review",
    pinned: true,
    created_at: "2026-12-02 09:12:04",
    updated_at: "2026-12-02 09:41:22",
  },
  {
    id: "demo-c2",
    title: "Model router weight tuning",
    pinned: false,
    created_at: "2026-12-01 18:02:10",
    updated_at: "2026-12-01 18:20:55",
  },
  {
    id: "demo-c3",
    title: "Memory schema — epistemic status",
    pinned: false,
    created_at: "2026-11-29 11:47:31",
    updated_at: "2026-11-29 11:58:02",
  },
];

export const demoMessages: Record<string, StoredMessage[]> = {
  "demo-c1": [
    {
      id: "demo-m1",
      role: "user",
      content: "Walk me through how the orchestrator prevents write conflicts.",
      created_at: "2026-12-02 09:12:04",
      status: "ok",
    },
    {
      id: "demo-m2",
      role: "assistant",
      content:
        "Every TaskSpec carries `paths_owned` — the files/dirs only that task may touch. The orchestrator plans the DAG so independent tasks get disjoint ownership sets; anything overlapping gets sequenced. A verification task then re-checks the outcome with a different model than the implementer.",
      model: "nous/hermes-4-405b",
      provider: "nous",
      reasoning:
        "The user is asking about D6 in DECISIONS.md. Keep it concrete: ownership → disjoint sets → sequencing → verification.",
      tokens_in: 812,
      tokens_out: 214,
      latency_ms: 1840,
      status: "ok",
      created_at: "2026-12-02 09:12:31",
      tool_calls: [
        {
          id: "demo-tc1",
          name: "fs.read",
          arguments: { path: "docs/DECISIONS.md", max_bytes: 65536 },
        },
      ],
    },
  ],
  "demo-c2": [
    {
      id: "demo-m3",
      role: "user",
      content: "Which models does the router prefer for coding tasks?",
      created_at: "2026-12-01 18:02:10",
      status: "ok",
    },
    {
      id: "demo-m4",
      role: "assistant",
      content:
        "Routing weights put capability first (tools + reasoning), then latency EMA, then failure count. For coding: models with tools support and reasoning support rank highest; ties break on lower latency EMA.",
      model: "nvidia/deepseek-v3.2",
      provider: "nvidia",
      tokens_in: 654,
      tokens_out: 178,
      latency_ms: 960,
      status: "ok",
      created_at: "2026-12-01 18:02:26",
    },
  ],
};

/* ----------------------------------------------------------------- models */

export const demoModels: ModelInfo[] = [
  {
    id: "nous/hermes-4-405b",
    provider: "nous",
    display_name: "Hermes 4 405B",
    context_length: 128000,
    modalities: ["text"],
    supports_tools: true,
    supports_vision: false,
    supports_reasoning: true,
    status: "healthy",
    latency_ms_ema: 1840,
    failure_count: 0,
    source: "discovery",
    discovered_at: "2026-12-02 08:00:11",
  },
  {
    id: "nvidia/deepseek-v3.2",
    provider: "nvidia",
    display_name: "DeepSeek V3.2",
    context_length: 163840,
    modalities: ["text"],
    supports_tools: true,
    supports_vision: false,
    supports_reasoning: true,
    status: "healthy",
    latency_ms_ema: 1180,
    failure_count: 0,
    source: "discovery",
    discovered_at: "2026-12-02 08:00:12",
  },
  {
    id: "nvidia/nemotron-ultra-253b",
    provider: "nvidia",
    display_name: "Nemotron Ultra 253B",
    context_length: 128000,
    modalities: ["text", "image"],
    supports_tools: true,
    supports_vision: true,
    supports_reasoning: false,
    status: "healthy",
    latency_ms_ema: 2240,
    failure_count: 1,
    source: "discovery",
    discovered_at: "2026-12-02 08:00:14",
  },
  {
    id: "openrouter/qwen-2.5-72b",
    provider: "openrouter",
    display_name: "Qwen 2.5 72B",
    context_length: 32768,
    modalities: ["text"],
    supports_tools: true,
    supports_vision: false,
    supports_reasoning: false,
    status: "degraded",
    latency_ms_ema: 5600,
    failure_count: 2,
    source: "catalog",
    discovered_at: "2026-12-02 08:00:15",
  },
  {
    id: "ollama/qwen3-8b",
    provider: "ollama",
    display_name: "Qwen3 8B (local)",
    context_length: 40960,
    modalities: ["text"],
    supports_tools: true,
    supports_vision: false,
    supports_reasoning: false,
    status: "healthy",
    latency_ms_ema: 420,
    failure_count: 0,
    source: "discovery",
    discovered_at: "2026-12-02 08:00:16",
  },
  {
    id: "anthropic/claude-sonnet-4.5",
    provider: "anthropic",
    display_name: "Claude Sonnet 4.5",
    context_length: 200000,
    modalities: ["text", "image"],
    supports_tools: true,
    supports_vision: true,
    supports_reasoning: true,
    status: "down",
    latency_ms_ema: null,
    failure_count: 3,
    source: "config",
    discovered_at: "2026-12-02 08:00:17",
  },
];

export const demoProviders: ProviderInfo[] = [
  {
    name: "nous",
    kind: "openai_compatible",
    base_url: "https://inference-api.nous-research.com/v1",
    key_env: "ATLAS_KEY_NOUS",
    status: "healthy",
    detail: "6 models discovered",
    latency_ms: 312,
    checked_at: now(),
  },
  {
    name: "nvidia",
    kind: "openai_compatible",
    base_url: "https://integrate.api.nvidia.com/v1",
    key_env: "ATLAS_KEY_NVIDIA",
    status: "healthy",
    detail: "14 models discovered",
    latency_ms: 285,
    checked_at: now(),
  },
  {
    name: "openrouter",
    kind: "openai_compatible",
    base_url: "https://openrouter.ai/api/v1",
    key_env: "ATLAS_KEY_OPENROUTER",
    status: "degraded",
    detail: "elevated latency on 2 models",
    latency_ms: 5400,
    checked_at: now(),
  },
  {
    name: "ollama",
    kind: "openai_compatible",
    base_url: "http://127.0.0.1:11434/v1",
    key_env: "",
    status: "healthy",
    detail: "local, 8 models",
    latency_ms: 38,
    checked_at: now(),
  },
  {
    name: "anthropic",
    kind: "anthropic",
    base_url: "https://api.anthropic.com",
    key_env: "ATLAS_KEY_ANTHROPIC",
    status: "down",
    detail: "401 — check key env var",
    latency_ms: null,
    checked_at: now(),
  },
];

export const demoHealth: Health = {
  status: "ok",
  version: "0.1.0-dev",
  providers: 5,
  models_count: 6,
};

export const demoSystemInspect: SystemInspect = {
  version: "0.1.0-dev",
  modules: {
    core: "ok",
    providers: "ok",
    router: "ok",
    memory: "ok",
    tools: "ok",
    orchestrator: "ok",
  },
  providers: demoProviders.map((p) => ({ name: p.name, status: p.status })),
};

/* ------------------------------------------------------------------ tasks */

export const demoTasks: TaskSpec[] = [
  {
    id: "task-root-7f3a",
    title: "Harden provider discovery",
    objective:
      "Discovery must be resilient: provider timeouts degrade one provider, never the registry read.",
    task_type: "reasoning",
    depends_on: [],
    paths_owned: ["backend/atlas/providers/"],
    inputs: {},
    assigned_model: "nous/hermes-4-405b",
    priority: 10,
    status: "done",
    result: { files_changed: 2, summary: "Added per-provider circuit breaker + timeout budget." },
    error: null,
    created_at: "2026-12-02 09:00:00",
    updated_at: "2026-12-02 09:12:44",
    started_at: "2026-12-02 09:00:02",
    finished_at: "2026-12-02 09:12:44",
  },
  {
    id: "task-a91c",
    title: "Implement circuit breaker tests",
    objective: "Table tests for the breaker state machine, incl. half-open transitions.",
    task_type: "qa",
    depends_on: ["task-root-7f3a"],
    paths_owned: ["tests/providers/"],
    inputs: {},
    assigned_model: "nvidia/deepseek-v3.2",
    priority: 5,
    status: "running",
    result: null,
    error: null,
    created_at: "2026-12-02 09:12:50",
    updated_at: "2026-12-02 09:14:02",
    started_at: "2026-12-02 09:13:01",
    finished_at: null,
  },
  {
    id: "task-b402",
    title: "Verify discovery docs match behavior",
    objective: "Re-read docs after code change; verification model differs from implementer.",
    task_type: "verification",
    depends_on: ["task-a91c"],
    paths_owned: ["docs/"],
    inputs: {},
    assigned_model: "ollama/qwen3-8b",
    priority: 4,
    status: "blocked",
    result: null,
    error: null,
    created_at: "2026-12-02 09:12:50",
    updated_at: "2026-12-02 09:14:02",
    started_at: null,
    finished_at: null,
  },
  {
    id: "task-c8e1",
    title: "Benchmark router latency EMA",
    objective: "Measure p50/p95 latency per candidate model for weighting.",
    task_type: "research",
    depends_on: [],
    paths_owned: ["benchmarks/"],
    inputs: {},
    assigned_model: "nvidia/deepseek-v3.2",
    priority: 2,
    status: "failed",
    result: null,
    error: "ProviderError [openrouter]: 429 rate limited after 3 retries",
    created_at: "2026-12-02 08:40:00",
    updated_at: "2026-12-02 08:49:12",
    started_at: "2026-12-02 08:40:03",
    finished_at: "2026-12-02 08:49:12",
  },
  {
    id: "task-d550",
    title: "Draft memory FTS query plan",
    objective: "FTS5 first; embeddings only if recall < 80% on benchmark set.",
    task_type: "writing",
    depends_on: ["task-c8e1"],
    paths_owned: ["docs/memory-plan.md"],
    inputs: {},
    assigned_model: null,
    priority: 1,
    status: "pending",
    result: null,
    error: null,
    created_at: "2026-12-02 08:49:30",
    updated_at: "2026-12-02 08:49:30",
    started_at: null,
    finished_at: null,
  },
];

export const demoAgents: AgentActivity[] = [
  {
    id: "agent-qa-01",
    agent_type: "qa",
    model: "nvidia/deepseek-v3.2",
    status: "running",
    current_task: "task-a91c",
    spawned_at: "2026-12-02 09:13:00",
    finished_at: null,
  },
  {
    id: "agent-ver-01",
    agent_type: "verification",
    model: "ollama/qwen3-8b",
    status: "idle",
    current_task: "task-b402",
    spawned_at: "2026-12-02 09:12:50",
    finished_at: null,
  },
  {
    id: "agent-res-02",
    agent_type: "research",
    model: "nvidia/deepseek-v3.2",
    status: "failed",
    current_task: "task-c8e1",
    spawned_at: "2026-12-02 08:40:00",
    finished_at: "2026-12-02 08:49:12",
  },
];

/* ----------------------------------------------------------------- memory */

export const demoMemories: MemoryItem[] = [
  {
    id: "mem-1",
    category: "semantic",
    content:
      "The router prefers models with tool + reasoning support for coding tasks; ties break on lower latency EMA.",
    epistemic_status: "verified",
    source: "docs/DECISIONS.md#D6",
    confidence: 0.92,
    tags: ["router", "coding", "weights"],
    created_at: "2026-12-02 09:12:04",
    updated_at: "2026-12-02 09:12:04",
    superseded_by: null,
  },
  {
    id: "mem-2",
    category: "project",
    content:
      "ATLAS frontend owns frontend/ only; backend is developed in parallel against the frozen API contract.",
    epistemic_status: "user_provided",
    source: "Mouadh, 2026-12-03",
    confidence: 1,
    tags: ["project", "workflow"],
    created_at: "2026-12-03 10:02:11",
    updated_at: "2026-12-03 10:02:11",
    superseded_by: null,
  },
  {
    id: "mem-3",
    category: "procedural",
    content:
      "Sensitive tool calls require explicit approval with a preview; all executions are audited with an args hash.",
    epistemic_status: "fact",
    source: "backend/atlas/core/schema.sql",
    confidence: 0.99,
    tags: ["tools", "permissions", "audit"],
    created_at: "2026-12-02 08:55:40",
    updated_at: "2026-12-02 08:55:40",
    superseded_by: null,
  },
  {
    id: "mem-4",
    category: "working",
    content: "Frontend TDD pass pending — run tsc --noEmit + build before handoff.",
    epistemic_status: "unknown",
    source: null,
    confidence: 0.4,
    tags: ["frontend", "todo"],
    created_at: "2026-12-03 22:40:03",
    updated_at: "2026-12-03 22:40:03",
    superseded_by: null,
  },
  {
    id: "mem-5",
    category: "episodic",
    content: "Last rebuild run: 5 files survived; test-name map was the only inventory.",
    epistemic_status: "source_attributed",
    source: "DISCOVERY_REPORT.md",
    confidence: 0.85,
    tags: ["history"],
    created_at: "2026-11-28 14:20:00",
    updated_at: "2026-11-28 14:20:00",
    superseded_by: null,
  },
  {
    id: "mem-6",
    category: "semantic",
    content: "Embedding retrieval is P2 — only if FTS5 recall underperforms.",
    epistemic_status: "hypothesis",
    source: "DECISIONS.md#D4",
    confidence: 0.6,
    tags: ["memory", "fts5"],
    created_at: "2026-12-01 09:00:00",
    updated_at: "2026-12-01 09:00:00",
    superseded_by: null,
  },
];

export const demoEvidence: Record<string, EvidenceLink[]> = {
  "mem-1": [
    {
      id: "ev-1",
      memory_id: "mem-1",
      source_type: "file",
      source_ref: "docs/DECISIONS.md",
      quote: "Routing weights put capability first (tools + reasoning), then latency EMA.",
      retrieved_at: "2026-12-02 09:12:04",
    },
  ],
  "mem-2": [
    {
      id: "ev-2",
      memory_id: "mem-2",
      source_type: "user",
      source_ref: "Mouadh",
      quote: "You OWN the entire frontend/ directory — do not touch backend/.",
      retrieved_at: "2026-12-03 10:02:11",
    },
  ],
};

/* ------------------------------------------------------------------ tools */

export const demoTools: ToolSpecJson[] = [
  {
    name: "fs.read",
    description: "Read a file inside the project workspace. Read-only.",
    input_schema: {
      type: "object",
      properties: { path: { type: "string" }, max_bytes: { type: "integer" } },
      required: ["path"],
    },
    permission: "auto",
    timeout_seconds: 15,
  },
  {
    name: "fs.write",
    description: "Write a file inside the project workspace. Reversible via git.",
    input_schema: {
      type: "object",
      properties: { path: { type: "string" }, content: { type: "string" } },
      required: ["path", "content"],
    },
    permission: "workspace",
    timeout_seconds: 30,
  },
  {
    name: "memory.search",
    description: "Full-text search over the memory store (FTS5).",
    input_schema: {
      type: "object",
      properties: { query: { type: "string" }, limit: { type: "integer" } },
      required: ["query"],
    },
    permission: "auto",
    timeout_seconds: 10,
  },
  {
    name: "http.fetch",
    description: "HTTP GET to an allowlisted host. No credentials are attached.",
    input_schema: {
      type: "object",
      properties: { url: { type: "string" } },
      required: ["url"],
    },
    permission: "workspace",
    timeout_seconds: 20,
  },
  {
    name: "shell",
    description: "Allowlisted shell command. Previewed before every run.",
    input_schema: {
      type: "object",
      properties: { cmd: { type: "string" } },
      required: ["cmd"],
    },
    permission: "sensitive",
    timeout_seconds: 60,
  },
];

export const demoAudit: AuditEntry[] = [
  {
    id: "au-1",
    tool_name: "fs.read",
    arguments: { path: "docs/API_CONTRACT.md" },
    arguments_sha: "9f2c1ab4",
    permission: "auto",
    actor: "atlas",
    approved: "auto",
    status: "ok",
    result: "68 lines",
    error: null,
    duration_ms: 4,
    request_id: "req-001",
    created_at: "2026-12-03 22:41:02",
  },
  {
    id: "au-2",
    tool_name: "memory.search",
    arguments: { query: "router weights", limit: 10 },
    arguments_sha: "1c77de03",
    permission: "auto",
    actor: "atlas",
    approved: "auto",
    status: "ok",
    result: "2 hits",
    error: null,
    duration_ms: 12,
    request_id: "req-002",
    created_at: "2026-12-03 22:41:05",
  },
  {
    id: "au-3",
    tool_name: "shell",
    arguments: { cmd: "pytest tests/providers -x" },
    arguments_sha: "5a10bb9e",
    permission: "sensitive",
    actor: "user",
    approved: "denied",
    status: "denied",
    result: null,
    error: null,
    duration_ms: 0,
    request_id: "req-003",
    created_at: "2026-12-03 22:41:30",
  },
  {
    id: "au-4",
    tool_name: "http.fetch",
    arguments: { url: "https://rsms.me/inter/" },
    arguments_sha: "77e1f0c2",
    permission: "workspace",
    actor: "atlas",
    approved: "auto",
    status: "error",
    result: null,
    error: "ETIMEDOUT after 20s",
    duration_ms: 20000,
    request_id: "req-004",
    created_at: "2026-12-03 22:42:11",
  },
];

/* --------------------------------------------------------------- settings */

export const demoSettings: SettingsMap = {
  data_dir: "D:/AI-Workstation/ATLAS/data",
  db_path: "D:/AI-Workstation/ATLAS/data/atlas.db",
  routing_weights: {
    capability: 0.45,
    latency_ema: 0.25,
    failure_penalty: 0.15,
    cost: 0.15,
  },
  default_complexity: "medium",
  max_parallel_tasks: 4,
};

/* ------------------------------------------------------- scripted WS frames */

/** Scripted server frames for demo-mode streaming. DEV MOCK — not a model. */
export function scriptedChatFrames(prompt: string): ServerFrame[] {
  const snippets = [
    `This is a DEV MOCK stream — the ATLAS backend was unreachable, so this conversation is scripted locally.\n\nYou asked: "${prompt.trim().slice(0, 140)}"`,
    "\n\nWhat a real stream looks like: reasoning frames, then deltas, then tool calls with previews, then usage, then done. Sensitive tools pause for approval right here — the tool_call card below shows how it renders.",
  ];
  const frames: ServerFrame[] = [
    { type: "start", model: "nous/hermes-4-405b", message_id: "demo-msg" },
    { type: "reasoning", text: "User is in demo mode. Show the streaming UI honestly." },
    { type: "tool_call", tool: "memory.search", arguments: { query: prompt.trim().slice(0, 60) || "atlas", limit: 5 }, permission: "auto" },
    { type: "tool_result", tool: "memory.search", ok: true, summary: "3 hits (dev mock)" },
    { type: "usage", usage: { input_tokens: 214, output_tokens: 133 } },
    { type: "done", message_id: "demo-msg", finish_reason: "stop" },
  ];
  // spread text deltas between the fixed frames
  return [
    frames[0],
    frames[1],
    { type: "delta", text: snippets[0] },
    { type: "delta", text: snippets[1] },
    ...frames.slice(2),
  ];
}

/** Replay scripted frames with human-ish delays (dev mock streaming). */
export async function* scriptedChatStream(
  prompt: string,
  delay = (ms: number) => new Promise((r) => setTimeout(r, ms)),
): AsyncGenerator<ServerFrame> {
  for (const frame of scriptedChatFrames(prompt)) {
    await delay(frame.type === "delta" ? 45 : frame.type === "reasoning" ? 250 : 300);
    yield frame;
  }
}