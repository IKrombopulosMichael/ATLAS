/**
 * Right inspector — contextual.
 * Chat route: active model + route reasoning, live task, tool activity,
 * pending approvals. Other routes: system summary (health, providers).
 */
import { useLocation } from "react-router-dom";
import { Link } from "react-router-dom";
import { fmtDuration, fmtLatency, fmtRelative, splitModelId } from "../lib/format";
import { StatusDot } from "../components/StatusDot";
import { Chip, KVRow, SectionHeader, Skeleton } from "../components/ui";
import { IconArrowRight, IconBolt, IconClock } from "../components/icons";
import { useApp } from "../state/AppProvider";
import { useChat } from "../state/ChatProvider";
import { useResource } from "../lib/useResource";
import { api } from "../lib/api";
import { demoProviders } from "../lib/mock";
import type { AgentActivity, ProviderInfo } from "../lib/types";

function useProviders(): ReturnType<typeof useResource<ProviderInfo[]>> {
  return useResource<ProviderInfo[]>(() => api.providers(), {
    demo: () => demoProviders,
    deps: [],
  });
}

function useAgents(): ReturnType<typeof useResource<AgentActivity[]>> {
  return useResource<AgentActivity[]>(() => api.listAgents(), {
    demo: () => [],
    deps: [],
  });
}

export function RightInspector({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { pathname } = useLocation();
  const onChat = pathname.startsWith("/chat");
  const { health } = useApp();
  const {
    stream,
    inspectorTask,
    toolEvents,
    routeDecision,
    routeError,
    messagesFor,
    conversations,
  } = useChat();

  const convId = pathname.startsWith("/chat/") ? pathname.split("/")[2] ?? null : null;
  const activeConv = conversations?.find((c) => c.id === convId) ?? null;
  const messages = messagesFor(convId);
  const lastAssistant = [...messages].reverse().find((m) => m.role === "assistant");
  const activeModel = stream?.model ?? routeDecision?.model ?? lastAssistant?.model ?? null;
  const parts = activeModel ? splitModelId(activeModel) : null;

  const providers = useProviders();
  const agents = useAgents();

  if (!open) return null;

  return (
    <aside className="flex w-[304px] shrink-0 flex-col border-l border-hairline bg-surface">
      <div className="flex h-12 items-center justify-between border-b border-hairline px-3">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.18em] text-faint">
          {onChat ? "Conversation context" : "System"}
        </h2>
        <button
          className="rounded-xs p-1 text-faint hover:text-ink"
          aria-label="Close inspector"
          onClick={onClose}
        >
          ▴
        </button>
      </div>

      <div className="flex-1 space-y-5 overflow-y-auto p-3">
        {onChat ? (
          <>
            {/* active conversation */}
            <section className="space-y-2">
              <SectionHeader title="Conversation" />
              {activeConv ? (
                <div className="rounded-md border border-hairline bg-raised p-2.5">
                  <p className="truncate text-[13px] text-ink">{activeConv.title}</p>
                  <p className="mt-0.5 font-technical text-[10px] text-faint">
                    {activeConv.id} · {messages.length} msgs
                  </p>
                </div>
              ) : (
                <p className="text-xs text-faint">
                  No conversation selected — open one from the sidebar to see context here.
                </p>
              )}
            </section>

            {/* active model */}
            <section className="space-y-2">
              <SectionHeader
                title="Active model"
                actions={
                  <Link
                    to="/models"
                    className="inline-flex items-center gap-1 text-[11px] text-accent hover:underline"
                  >
                    registry <IconArrowRight size={10} />
                  </Link>
                }
              />
              {activeModel && parts ? (
                <div className="rounded-md border border-accent-line bg-accent-soft/50 p-2.5">
                  <div className="flex items-center gap-2">
                    <StatusDot status={stream?.status === "streaming" ? "running" : "ok"} />
                    <span className="font-technical truncate text-ink">{activeModel}</span>
                  </div>
                  <p className="mt-1 text-[11px] text-faint">
                    provider <span className="font-technical text-muted">{parts.provider}</span>
                  </p>
                </div>
              ) : (
                <p className="text-xs text-faint">No routed model yet — send a message to route.</p>
              )}
              {(routeDecision?.reason || routeError) && (
                <div className="rounded-md border border-hairline bg-raised p-2.5">
                  <p className="mb-1 text-[10px] uppercase tracking-wide text-faint">
                    Why this model
                  </p>
                  {routeDecision ? (
                    <>
                      <p className="text-xs leading-relaxed text-muted">{routeDecision.reason}</p>
                      <p className="mt-1.5 font-technical text-[10px] text-faint">
                        policy: {routeDecision.policy ?? "default"}
                        {routeDecision.alternatives?.length
                          ? ` · → ${routeDecision.alternatives.slice(0, 3).join(", ")}`
                          : ""}
                      </p>
                    </>
                  ) : (
                    <p className="text-xs leading-relaxed text-bad">{routeError}</p>
                  )}
                </div>
              )}
            </section>

            {/* stream telemetry */}
            {stream && (
              <section className="space-y-2">
                <SectionHeader title="Live stream" />
                <div className="rounded-md border border-hairline bg-raised p-2.5 text-[11px]">
                  <KVRow k="state" v={<span className="text-accent">{stream.status}</span>} />
                  <KVRow k="elapsed" v={fmtDuration(Date.now() - stream.startedAt)} />
                  <KVRow
                    k="tokens"
                    v={`${stream.tokensIn} in · ${stream.tokensOut} out`}
                  />
                  {lastAssistant?.latency_ms != null && !stream.active && (
                    <KVRow k="last latency" v={fmtLatency(lastAssistant.latency_ms)} />
                  )}
                </div>
              </section>
            )}

            {/* live task */}
            {inspectorTask && (
              <section className="space-y-2">
                <SectionHeader title="Live task" />
                <Link
                  to="/agents"
                  className="block rounded-md border border-hairline bg-raised p-2.5 transition-colors hover:border-hairline-strong"
                >
                  <div className="flex items-center gap-2">
                    <StatusDot status={inspectorTask.task.status} />
                    <span className="truncate text-[13px] text-ink">{inspectorTask.task.title}</span>
                  </div>
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    <Chip tone="mono">{inspectorTask.task.task_type}</Chip>
                    <Chip tone="default">{inspectorTask.task.status}</Chip>
                  </div>
                </Link>
              </section>
            )}

            {/* tool activity */}
            <section className="space-y-2">
              <SectionHeader title="Tool activity" />
              {toolEvents.length === 0 && (stream?.toolCalls.length ?? 0) === 0 ? (
                <p className="text-xs text-faint">
                  No tool calls this turn. Auto-tier tools run silently; sensitive ones ask you
                  first.
                </p>
              ) : (
                <ul className="space-y-1">
                  {(stream?.toolCalls ?? []).map((tc) => (
                    <li
                      key={tc.key}
                      className="flex items-center gap-2 rounded-xs border border-hairline bg-raised px-2 py-1.5"
                    >
                      <StatusDot
                        status={tc.status === "running" ? "running" : tc.status === "ok" ? "ok" : "error"}
                      />
                      <span className="flex-1 truncate font-technical text-[11px] text-muted">
                        {tc.tool}
                      </span>
                      {tc.permission && <Chip tone="mono">{tc.permission}</Chip>}
                    </li>
                  ))}
                  {toolEvents.map((e) => (
                    <li
                      key={e.key}
                      className="flex items-center gap-2 rounded-xs border border-hairline px-2 py-1.5"
                    >
                      <StatusDot status={e.ok == null ? "running" : e.ok ? "ok" : "error"} />
                      <span className="flex-1 truncate font-technical text-[11px] text-faint">
                        {e.tool}
                      </span>
                      <span className="font-technical text-[10px] text-faint">
                        {fmtRelative(new Date(e.at).toISOString())}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </>
        ) : (
          <>
            {/* system summary for non-chat routes */}
            <section className="space-y-2">
              <SectionHeader title="Backend" />
              <div className="rounded-md border border-hairline bg-raised p-2.5">
                {health ? (
                  <>
                    <KVRow k="status" v={health.status} tone="ok" />
                    <KVRow k="version" v={health.version} />
                    <KVRow k="providers" v={String(health.providers)} />
                    <KVRow k="models" v={String(health.models_count)} />
                  </>
                ) : (
                  <p className="text-xs text-bad">Backend unreachable.</p>
                )}
              </div>
            </section>

            <section className="space-y-2">
              <SectionHeader
                title="Providers"
                actions={
                  <Link to="/settings" className="text-[11px] text-accent hover:underline">
                    manage
                  </Link>
                }
              />
              {providers.loading && <Skeleton className="h-16" />}
              {providers.error != null && !providers.isDemo && (
                <p className="text-xs text-faint">Provider list unavailable (names only).</p>
              )}
              {providers.data && (
                <ul className="space-y-1">
                  {providers.data.map((p) => (
                    <li
                      key={p.name}
                      className="flex items-center gap-2 rounded-xs border border-hairline bg-raised px-2 py-1.5"
                    >
                      <StatusDot status={p.status} />
                      <span className="flex-1 truncate font-technical text-[11px] text-muted">
                        {p.name}
                      </span>
                      <span className="font-technical text-[10px] text-faint">
                        {p.latency_ms != null ? fmtLatency(p.latency_ms) : p.kind}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {agents.data && agents.data.length > 0 && (
              <section className="space-y-2">
                <SectionHeader
                  title="Agents"
                  actions={
                    <Link to="/agents" className="text-[11px] text-accent hover:underline">
                      tasks
                    </Link>
                  }
                />
                <ul className="space-y-1">
                  {agents.data.slice(0, 6).map((a) => (
                    <li
                      key={a.id}
                      className="flex items-center gap-2 rounded-xs border border-hairline px-2 py-1.5"
                    >
                      <StatusDot status={a.status} />
                      <span className="flex-1 truncate text-[11px] text-muted">
                        {a.agent_type}
                        {a.current_task ? " → " + a.current_task.slice(0, 10) : ""}
                      </span>
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </>
        )}
      </div>

      <div className="space-y-1 border-t border-hairline px-3 py-2 text-[10px] text-faint">
        <p className="flex items-center gap-1.5">
          <IconBolt size={10} /> frames: start · delta · reasoning · tool_call · tool_result ·
          approval_required · task_update · usage · done · error
        </p>
        <p className="flex items-center gap-1.5">
          <IconClock size={10} /> inspector polls providers/agents every 10s
        </p>
      </div>
    </aside>
  );
}