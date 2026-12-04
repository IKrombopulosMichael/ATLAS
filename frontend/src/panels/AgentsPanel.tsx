/**
 * Agents / Tasks panel — objective submit (orchestrator decomposes), task
 * cards with dependencies, progress, cancel; agent activity strip.
 * Polls /api/tasks + /api/agents every 5s.
 */
import { useState } from "react";
import { Link } from "react-router-dom";
import clsx from "clsx";
import { fmtRelative, prettyJson, truncate } from "../lib/format";
import {
  Button,
  Chip,
  EmptyState,
  ErrorState,
  SectionHeader,
  Select,
  Skeleton,
  TextArea,
} from "../components/ui";
import { StatusDot } from "../components/StatusDot";
import { DemoRibbon } from "../components/DemoRibbon";
import { IconBolt, IconBranch, IconStop } from "../components/icons";
import { api } from "../lib/api";
import { useResource } from "../lib/useResource";
import { demoAgents, demoTasks } from "../lib/mock";
import { useToast } from "../state/ToastProvider";
import type { AgentActivity, TaskSpec, TaskStatus } from "../lib/types";

const STATUS_ORDER: TaskStatus[] = [
  "running",
  "pending",
  "blocked",
  "done",
  "failed",
  "cancelled",
];

const STATUS_TONE: Record<string, "ok" | "warn" | "bad" | "info" | "mono"> = {
  running: "info",
  pending: "warn",
  blocked: "warn",
  done: "ok",
  failed: "bad",
  cancelled: "mono",
};

function TaskProgress({ status }: { status: string }) {
  const step = (label: string, active: boolean, current: boolean) => (
    <span
      className={clsx(
        "flex items-center gap-1 text-[10px] uppercase tracking-wide",
        current ? "text-accent" : active ? "text-muted" : "text-faint",
      )}
    >
      <span
        className={clsx(
          "inline-block h-1.5 w-1.5 rounded-full",
          current ? "bg-accent dot-pulse" : active ? "bg-muted" : "bg-faint/50",
        )}
      />
      {label}
    </span>
  );
  return (
    <div className="flex items-center gap-2">
      {step("queued", status !== "pending" ? true : false, status === "pending")}
      <span className="h-px w-3 bg-hairline-strong" />
      {step("running", status === "done" || status === "failed" || status === "cancelled", status === "running")}
      <span className="h-px w-3 bg-hairline-strong" />
      {step("settled", status === "done" || status === "failed" || status === "cancelled", status === "done")}
    </div>
  );
}

export function AgentsPanel() {
  const { push } = useToast();
  const [statusFilter, setStatusFilter] = useState("");
  const [objective, setObjective] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const tasks = useResource<TaskSpec[]>(
    () => api.listTasks({ status: statusFilter || undefined }),
    { demo: () => demoTasks, deps: [statusFilter], pollMs: 5000 },
  );
  const agents = useResource<AgentActivity[]>(() => api.listAgents(), {
    demo: () => demoAgents,
    deps: [],
    pollMs: 5000,
  });

  const all = tasks.data ?? [];
  const sorted = [...all].sort((a, b) => {
    const ai = STATUS_ORDER.indexOf(a.status);
    const bi = STATUS_ORDER.indexOf(b.status);
    if (ai !== bi) return ai - bi;
    return (b.priority ?? 0) - (a.priority ?? 0);
  });
  const titleById = new Map(all.map((t) => [t.id, t.title]));

  const runIds = new Set(all.map((t) => t.id));

  const submitObjective = async () => {
    const text = objective.trim();
    if (!text) return;
    setSubmitting(true);
    try {
      const res = await api.submitObjective({ objective: text });
      push("ok", "Objective submitted", `root task: ${res.root_task_id}`);
      setObjective("");
      tasks.reload();
    } catch (e) {
      push("bad", "Could not submit objective", (e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  const cancelTask = async (id: string) => {
    try {
      await api.cancelTask(id);
      push("ok", "Cancellation requested", id);
      tasks.reload();
    } catch (e) {
      push("bad", "Cancel failed", (e as Error).message);
    }
  };

  return (
    <div className="flex h-full flex-col">
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-hairline px-4">
        <SectionHeader title="Agents & tasks" hint="Orchestrator decomposes objectives into a task DAG" />
        <div className="flex-1" />
        <Select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="!w-36 !py-1"
        >
          <option value="">all statuses</option>
          {STATUS_ORDER.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </Select>
        <Button variant="ghost" size="sm" onClick={tasks.reload}>
          Refresh
        </Button>
      </header>

      <DemoRibbon what="Tasks panel" />

      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[900px] space-y-5 p-4">
          {/* objective submit */}
          <section className="rounded-md border border-hairline bg-surface p-3">
            <SectionHeader
              title="Submit objective"
              hint="Plain-language goal — the orchestrator plans the DAG, assigns owned paths, and independent tasks run in parallel."
            />
            <TextArea
              value={objective}
              onChange={(e) => setObjective(e.target.value)}
              rows={2}
              className="mt-2"
              placeholder="e.g. Audit the frontend API client against docs/API_CONTRACT.md and list mismatches."
            />
            <div className="mt-2 flex items-center gap-2">
              <Button variant="primary" size="sm" onClick={submitObjective} disabled={submitting || !objective.trim()}>
                <IconBolt size={12} />
                {submitting ? "Submitting…" : "Decompose & run"}
              </Button>
              <span className="font-technical text-[10px] text-faint">
                POST /api/objectives → {"{ root_task_id }"}
              </span>
            </div>
          </section>

          {/* agent strip */}
          {agents.data && agents.data.length > 0 && (
            <section>
              <SectionHeader title="Agents" hint="Specialist loops bound to tools + a routed model" />
              <div className="mt-2 flex flex-wrap gap-2">
                {agents.data.map((a) => (
                  <span
                    key={a.id}
                    className="flex items-center gap-2 rounded-xs border border-hairline bg-raised px-2 py-1.5"
                  >
                    <StatusDot status={a.status} />
                    <span className="text-[12px] text-muted">{a.agent_type}</span>
                    {a.model && <Chip tone="mono">{a.model}</Chip>}
                    {a.current_task && <Chip tone="mono">→ {truncate(a.current_task, 10)}</Chip>}
                  </span>
                ))}
              </div>
            </section>
          )}

          {/* task list */}
          <section>
            <SectionHeader
              title={`Tasks (${all.length})`}
              hint="Dependencies sequence; paths_owned prevents write conflicts; verification uses a different model."
            />

            {tasks.loading && all.length === 0 && (
              <div className="mt-2 space-y-2">
                {[0, 1, 2].map((i) => (
                  <Skeleton key={i} className="h-24" />
                ))}
              </div>
            )}

            {tasks.error != null && !tasks.isDemo && (
              <div className="mt-2">
                <ErrorState
                  error={tasks.error}
                  onRetry={tasks.reload}
                  title="Could not load tasks (endpoint may be 404 — orchestrator not mounted yet)"
                  action={
                    tasks.hasDemo ? (
                      <Button variant="ghost" size="sm" onClick={tasks.loadDemo}>
                        Load demo tasks
                      </Button>
                    ) : undefined
                  }
                />
              </div>
            )}

            {!tasks.loading && all.length === 0 && !tasks.error && (
              <div className="mt-2">
                <EmptyState
                  title="No tasks yet"
                  hint="Submit an objective above, or create a task directly via POST /api/tasks. Running tasks stream task_update frames into the chat inspector."
                />
              </div>
            )}

            <div className="mt-2 space-y-2">
              {sorted.map((t) => {
                const expanded = expandedId === t.id;
                const canCancel = t.status === "running" || t.status === "pending";
                return (
                  <article key={t.id} className="rounded-md border border-hairline bg-surface p-3">
                    <div className="flex items-start gap-2">
                      <StatusDot status={t.status} className="mt-1" />
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <h3 className="text-[13px] font-medium text-ink">{t.title}</h3>
                          <Chip tone={STATUS_TONE[t.status] ?? "mono"}>{t.status}</Chip>
                          <Chip tone="mono">{t.task_type}</Chip>
                          {t.assigned_model && <Chip tone="accent">{t.assigned_model}</Chip>}
                          {(t.priority ?? 0) > 0 && <Chip tone="mono">p{t.priority}</Chip>}
                        </div>
                        <p className="mt-1 text-[12px] leading-relaxed text-muted">
                          {truncate(t.objective.replace(/\s+/g, " "), 180)}
                        </p>

                        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1">
                          <TaskProgress status={t.status} />
                          {t.depends_on.length > 0 && (
                            <span className="flex items-center gap-1 text-[10px] text-faint">
                              <IconBranch size={10} />
                              after
                              {t.depends_on.map((d) => (
                                <Chip
                                  key={d}
                                  tone={runIds.has(d) ? "mono" : "bad"}
                                  title={runIds.has(d) ? titleById.get(d) ?? d : "unknown task id"}
                                >
                                  {truncate(d, 10)}
                                </Chip>
                              ))}
                            </span>
                          )}
                          {t.paths_owned.length > 0 && (
                            <span className="flex flex-wrap items-center gap-1 text-[10px] text-faint">
                              owns
                              {t.paths_owned.map((p) => (
                                <Chip key={p} tone="mono">
                                  {p}
                                </Chip>
                              ))}
                            </span>
                          )}
                          <span className="font-technical text-[10px] text-faint">
                            {fmtRelative(t.updated_at)}
                          </span>
                        </div>

                        {t.error && (
                          <p className="mt-1.5 rounded-xs border border-bad/30 bg-bad-soft px-2 py-1 text-[11px] text-bad">
                            {t.error}
                          </p>
                        )}

                        {expanded && (
                          <div className="mt-2 space-y-2">
                            <div className="font-technical text-[10px] text-faint">
                              <div>id: {t.id}</div>
                              <div>
                                created {t.created_at} · started {t.started_at ?? "—"} · finished{" "}
                                {t.finished_at ?? "—"}
                              </div>
                            </div>
                            {Object.keys(t.inputs ?? {}).length > 0 && (
                              <div>
                                <p className="text-[10px] uppercase tracking-wide text-faint">inputs</p>
                                <pre className="overflow-auto rounded-xs border border-hairline bg-bg p-2 font-technical text-[11px] text-muted">
                                  {prettyJson(t.inputs)}
                                </pre>
                              </div>
                            )}
                            {t.result != null && Object.keys(t.result).length > 0 && (
                              <div>
                                <p className="text-[10px] uppercase tracking-wide text-faint">result</p>
                                <pre className="overflow-auto rounded-xs border border-hairline bg-bg p-2 font-technical text-[11px] text-muted">
                                  {prettyJson(t.result)}
                                </pre>
                              </div>
                            )}
                            <Link
                              to="/tools"
                              className="text-[11px] text-accent hover:underline"
                            >
                              view tool audit →
                            </Link>
                          </div>
                        )}

                        <div className="mt-2 flex items-center gap-2">
                          <Button
                            variant="subtle"
                            size="sm"
                            onClick={() => setExpandedId(expanded ? null : t.id)}
                          >
                            {expanded ? "Hide detail" : "Detail"}
                          </Button>
                          {canCancel && (
                            <Button variant="danger" size="sm" onClick={() => void cancelTask(t.id)}>
                              <IconStop size={11} />
                              Cancel
                            </Button>
                          )}
                        </div>
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}