/**
 * Tools panel — registry with permission-tier dropdowns (PATCH /api/tools/{name})
 * and the execution audit feed (GET /api/audit). Tiers per D5:
 * auto → workspace → sensitive (previewed + approved) → denied.
 */
import { useState } from "react";
import clsx from "clsx";
import { fmtDuration, fmtRelative, prettyJson, truncate } from "../lib/format";
import {
  Button,
  Chip,
  EmptyState,
  ErrorState,
  SectionHeader,
  Select,
  Skeleton,
} from "../components/ui";
import { StatusDot } from "../components/StatusDot";
import { DemoRibbon } from "../components/DemoRibbon";
import { IconChevron } from "../components/icons";
import { api } from "../lib/api";
import { useResource } from "../lib/useResource";
import { demoAudit, demoTools } from "../lib/mock";
import { useToast } from "../state/ToastProvider";
import type { AuditEntry, PermissionTier, ToolSpecJson } from "../lib/types";

const TIERS: PermissionTier[] = ["auto", "workspace", "sensitive", "denied"];

const TIER_TONE: Record<string, "ok" | "mono" | "warn" | "bad"> = {
  auto: "ok",
  workspace: "mono",
  sensitive: "warn",
  denied: "bad",
};

const TIER_HELP: Record<string, string> = {
  auto: "Read-only. Runs freely, still audited.",
  workspace: "Reversible, inside the project workspace. Audited.",
  sensitive: "Requires explicit approval with a preview before every execution.",
  denied: "Never executes — calls are refused and audited as denied.",
};

export function ToolsPanel() {
  const { push } = useToast();
  const tools = useResource<ToolSpecJson[]>(() => api.listTools(), {
    demo: () => demoTools,
    deps: [],
  });
  const audit = useResource<AuditEntry[]>(() => api.listAudit({ limit: 100 }), {
    demo: () => demoAudit,
    deps: [],
    pollMs: 10_000,
  });

  const [expanded, setExpanded] = useState<string | null>(null);
  const [pendingTier, setPendingTier] = useState<string | null>(null);

  const setTier = async (name: string, permission: PermissionTier) => {
    setPendingTier(name);
    try {
      await api.setToolPermission(name, permission);
      push("ok", "Permission updated", `${name} → ${permission}`);
      tools.reload();
    } catch (e) {
      push("bad", "Could not update permission", (e as Error).message);
    } finally {
      setPendingTier(null);
    }
  };

  const rows = tools.data ?? [];
  const auditRows = audit.data ?? [];

  return (
    <div className="flex h-full flex-col">
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-hairline px-4">
        <SectionHeader title="Tools & permissions" hint="JSON-schema tools, four tiers, every execution audited" />
        <div className="flex-1" />
        <Button variant="ghost" size="sm" onClick={audit.reload}>
          Refresh audit
        </Button>
      </header>

      <DemoRibbon what="Tools panel" />

      <div className="flex-1 overflow-y-auto p-4">
        <div className="mx-auto max-w-[980px] space-y-5">
          {/* registry */}
          <section>
            {tools.loading && rows.length === 0 && (
              <div className="space-y-2">
                {[0, 1, 2].map((i) => (
                  <Skeleton key={i} className="h-14" />
                ))}
              </div>
            )}

            {tools.error != null && !tools.isDemo && (
              <ErrorState
                error={tools.error}
                onRetry={tools.reload}
                title="Could not load the tool registry"
                action={
                  tools.hasDemo ? (
                    <Button variant="ghost" size="sm" onClick={tools.loadDemo}>
                      Load demo registry
                    </Button>
                  ) : undefined
                }
              />
            )}

            {!tools.loading && rows.length === 0 && tools.error == null && (
              <EmptyState
                title="No tools registered"
                hint="The backend registers its toolset at boot — fs, memory, http, shell are permissioned tools, not backdoors."
              />
            )}

            <div className="space-y-2">
              {rows.map((t) => (
                <article key={t.name} className="rounded-md border border-hairline bg-surface p-3">
                  <div className="flex items-start gap-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-technical text-[13px] text-ink">{t.name}</span>
                        <Chip tone={TIER_TONE[t.permission] ?? "mono"} title={TIER_HELP[t.permission]}>
                          {t.permission}
                        </Chip>
                        <span className="font-technical text-[10px] text-faint">
                          timeout {t.timeout_seconds ?? 60}s
                        </span>
                      </div>
                      <p className="mt-1 text-[12px] leading-relaxed text-muted">{t.description}</p>
                      <button
                        className="mt-1 flex items-center gap-1 text-[11px] text-accent hover:underline"
                        onClick={() => setExpanded(expanded === t.name ? null : t.name)}
                      >
                        <IconChevron
                          size={10}
                          className={clsx("transition-transform", expanded === t.name && "rotate-180")}
                        />
                        input schema
                      </button>
                      {expanded === t.name && (
                        <pre className="mt-1.5 max-h-48 overflow-auto rounded-xs border border-hairline bg-bg p-2 font-technical text-[11px] text-muted">
                          {prettyJson(t.input_schema)}
                        </pre>
                      )}
                    </div>

                    <div className="flex shrink-0 items-center gap-2">
                      <span className="text-[11px] text-faint">tier</span>
                      <Select
                        value={t.permission}
                        onChange={(e) => void setTier(t.name, e.target.value)}
                        disabled={pendingTier === t.name}
                        className="!w-32 !py-1"
                      >
                        {TIERS.map((tier) => (
                          <option key={tier} value={tier}>
                            {tier}
                          </option>
                        ))}
                      </Select>
                    </div>
                  </div>
                </article>
              ))}
            </div>
          </section>

          {/* audit feed */}
          <section>
            <SectionHeader
              title="Execution audit"
              hint="Actor, args hash, permission, approval, result, duration — every call, every time."
            />

            {audit.error != null && !audit.isDemo && (
              <div className="mt-2">
                <ErrorState
                  error={audit.error}
                  onRetry={audit.reload}
                  title="Could not load the audit log (endpoint may be 404)"
                />
              </div>
            )}

            {!audit.loading && auditRows.length === 0 && audit.error == null && (
              <div className="mt-2">
                <EmptyState title="No executions yet" hint="The audit log fills as tools run." />
              </div>
            )}

            {auditRows.length > 0 && (
              <div className="mt-2 overflow-x-auto rounded-md border border-hairline">
                <table className="w-full border-collapse text-[12px]">
                  <thead>
                    <tr className="border-b border-hairline bg-surface text-left text-[10px] uppercase tracking-[0.14em] text-faint">
                      <th className="px-3 py-2 font-medium">time</th>
                      <th className="px-3 py-2 font-medium">tool</th>
                      <th className="px-3 py-2 font-medium">actor</th>
                      <th className="px-3 py-2 font-medium">tier</th>
                      <th className="px-3 py-2 font-medium">approved</th>
                      <th className="px-3 py-2 font-medium">status</th>
                      <th className="px-3 py-2 font-medium">duration</th>
                      <th className="px-3 py-2 font-medium">args sha</th>
                    </tr>
                  </thead>
                  <tbody>
                    {auditRows.map((a) => (
                      <tr
                        key={a.id}
                        className="border-b border-hairline last:border-0 hover:bg-white/[0.02]"
                      >
                        <td className="px-3 py-1.5 font-technical text-faint" title={a.created_at}>
                          {fmtRelative(a.created_at)}
                        </td>
                        <td className="px-3 py-1.5">
                          <span className="font-technical text-ink">{a.tool_name}</span>
                          {a.arguments && (
                            <span className="ml-1.5 font-technical text-[10px] text-faint">
                              {truncate(
                                typeof a.arguments === "string"
                                  ? a.arguments
                                  : prettyJson(a.arguments).replace(/\s+/g, " "),
                                48,
                              )}
                            </span>
                          )}
                          {a.status === "error" && a.error && (
                            <span className="ml-1.5 text-[10px] text-bad">{truncate(a.error, 40)}</span>
                          )}
                        </td>
                        <td className="px-3 py-1.5 text-muted">{a.actor}</td>
                        <td className="px-3 py-1.5">
                          <Chip tone={TIER_TONE[a.permission] ?? "mono"}>{a.permission}</Chip>
                        </td>
                        <td className="px-3 py-1.5">
                          {a.approved ? (
                            <Chip tone={a.approved === "denied" ? "bad" : a.approved === "approved" ? "ok" : "mono"}>
                              {a.approved}
                            </Chip>
                          ) : (
                            <span className="text-faint">—</span>
                          )}
                        </td>
                        <td className="px-3 py-1.5">
                          <span className="flex items-center gap-1.5">
                            <StatusDot
                              status={a.status === "ok" ? "ok" : a.status === "denied" ? "error" : "error"}
                            />
                            <span className="text-[11px] text-muted">{a.status}</span>
                          </span>
                        </td>
                        <td className="px-3 py-1.5 font-technical text-muted">{fmtDuration(a.duration_ms)}</td>
                        <td className="px-3 py-1.5 font-technical text-[10px] text-faint">
                          {a.arguments_sha ?? "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}