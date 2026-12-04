/**
 * Models panel — registry table with filters, discovery, per-provider health
 * checks, and the route-explainer modal (RouteDecision + why).
 * A 404 from /api/models renders an honest error state, never a placeholder.
 */
import { useState } from "react";
import {
  Button,
  Chip,
  EmptyState,
  ErrorState,
  Field,
  IconButton,
  Modal,
  SectionHeader,
  Select,
  Skeleton,
  TextInput,
} from "../components/ui";
import { StatusDot } from "../components/StatusDot";
import { DemoRibbon } from "../components/DemoRibbon";
import {
  IconBolt,
  IconCheck,
  IconRefresh,
  IconSearch,
} from "../components/icons";
import { api } from "../lib/api";
import { useResource } from "../lib/useResource";
import { demoModels, demoProviders } from "../lib/mock";
import { fmtContextLen, fmtLatency, fmtRelative, prettyJson } from "../lib/format";
import { useToast } from "../state/ToastProvider";
import type { ModelInfo, ProviderInfo, RouteDecision, RouteRequest } from "../lib/types";

const TASK_TYPES = [
  "chat",
  "reasoning",
  "coding",
  "vision",
  "research",
  "summary",
  "classification",
  "verification",
];

function CapChip({ label, on }: { label: string; on: boolean }) {
  return (
    <Chip tone={on ? "accent" : "mono"} title={on ? `supports ${label}` : `no ${label}`}>
      {on ? <IconCheck size={9} /> : <span className="text-faint">—</span>}
      {label}
    </Chip>
  );
}

export function ModelsPanel() {
  const { push } = useToast();
  const [q, setQ] = useState("");
  const [provider, setProvider] = useState("");
  const [status, setStatus] = useState("");

  const models = useResource<ModelInfo[]>(
    () =>
      api.models({
        q: q || undefined,
        provider: provider || undefined,
        status: status || undefined,
      }),
    { demo: () => demoModels, deps: [q, provider, status] },
  );
  const providers = useResource<ProviderInfo[]>(() => api.providers(), {
    demo: () => demoProviders,
    deps: [],
  });

  const [routerOpen, setRouterOpen] = useState(false);
  const [explaining, setExplaining] = useState(false);
  const [decision, setDecision] = useState<RouteDecision | null>(null);
  const [explainError, setExplainError] = useState<string | null>(null);
  const [req, setReq] = useState<RouteRequest>({
    task_type: "chat",
    complexity: "medium",
    needs_tools: true,
    needs_vision: false,
    needs_reasoning: false,
    context_estimate: 0,
  });

  const providerNames = (providers.data ?? []).map((p) => p.name);

  const runDiscover = async () => {
    try {
      const res = await api.discoverModels();
      const counts = Object.entries(res)
        .map(([k, v]) => `${k}=${String(v)}`)
        .join(" · ");
      push("ok", "Discovery finished", counts || "providers re-probed");
      models.reload();
      providers.reload();
    } catch (e) {
      push("bad", "Discovery failed", (e as Error).message);
    }
  };

  const runCheck = async (name: string) => {
    try {
      const res = await api.checkProvider(name);
      push(res.status === "healthy" ? "ok" : "warn", `${name}: ${res.status}`, res.detail || undefined);
      providers.reload();
      models.reload();
    } catch (e) {
      push("bad", `Health check failed: ${name}`, (e as Error).message);
    }
  };

  const runExplain = async () => {
    setExplaining(true);
    setExplainError(null);
    setDecision(null);
    try {
      const d = await api.routeExplain(req);
      setDecision(d);
    } catch (e) {
      setExplainError((e as Error).message);
    } finally {
      setExplaining(false);
    }
  };

  return (
    <div className="flex h-full flex-col">
      <header className="flex h-12 shrink-0 items-center gap-2 border-b border-hairline px-4">
        <SectionHeader title="Model registry" hint="Discovered dynamically — no hardcoded model names" />
        <div className="flex flex-1 items-center gap-2">
          <div className="relative w-48">
            <IconSearch size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-faint" />
            <TextInput
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="filter id / name"
              className="!py-1 !pl-7"
            />
          </div>
          <Select value={provider} onChange={(e) => setProvider(e.target.value)} className="!w-36 !py-1">
            <option value="">all providers</option>
            {providerNames.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </Select>
          <Select value={status} onChange={(e) => setStatus(e.target.value)} className="!w-32 !py-1">
            <option value="">any status</option>
            <option value="healthy">healthy</option>
            <option value="degraded">degraded</option>
            <option value="down">down</option>
            <option value="unknown">unknown</option>
          </Select>
        </div>
        <IconButton label="Refresh" onClick={models.reload}>
          <IconRefresh size={13} />
        </IconButton>
        <Button variant="primary" size="sm" onClick={runDiscover}>
          <IconBolt size={12} />
          Discover
        </Button>
        <Button variant="ghost" size="sm" onClick={() => setRouterOpen(true)}>
          Route explainer
        </Button>
      </header>

      <DemoRibbon what="Models panel" />

      {/* provider strip */}
      <div className="flex flex-wrap items-center gap-2 border-b border-hairline px-4 py-2">
        <span className="text-[11px] uppercase tracking-wide text-faint">providers</span>
        {providers.loading && <Skeleton className="w-40" />}
        {providers.error != null && !providers.isDemo && (
          <span className="text-[11px] text-faint">
            provider statuses unavailable — /api/providers returned an error
          </span>
        )}
        {(providers.data ?? []).map((p) => (
          <span
            key={p.name}
            className="flex items-center gap-1.5 rounded-xs border border-hairline bg-raised px-2 py-[3px]"
            title={p.detail || p.status}
          >
            <StatusDot status={p.status} />
            <span className="font-technical text-[11px] text-muted">{p.name}</span>
            {p.latency_ms != null && (
              <span className="font-technical text-[10px] text-faint">
                {fmtLatency(p.latency_ms)}
              </span>
            )}
            <button
              className="ml-1 text-[10px] text-accent hover:underline"
              onClick={() => void runCheck(p.name)}
            >
              check
            </button>
          </span>
        ))}
        {providers.data && (
          <Button
            variant="ghost"
            size="sm"
            className="ml-auto"
            onClick={() => {
              for (const p of providers.data ?? []) void runCheck(p.name);
            }}
          >
            <IconRefresh size={11} />
            Check all
          </Button>
        )}
      </div>

      {/* table */}
      <div className="flex-1 overflow-auto">
        {models.loading && (
          <div className="space-y-2 p-4">
            {[0, 1, 2, 3, 4].map((i) => (
              <Skeleton key={i} className="h-9" />
            ))}
          </div>
        )}

        {models.error != null && !models.isDemo && (
          <div className="p-4">
            <ErrorState
              error={models.error}
              onRetry={models.reload}
              title="Could not load the model registry"
              action={
                models.hasDemo ? (
                  <Button variant="ghost" size="sm" onClick={models.loadDemo}>
                    Load demo registry
                  </Button>
                ) : undefined
              }
            />
          </div>
        )}

        {models.data && models.data.length === 0 && (
          <div className="p-4">
            <EmptyState
              title="No models match these filters"
              hint="Run discovery across providers, or clear the filters. The registry only contains what discovery or the bundled catalog found."
              action={
                <Button variant="primary" size="sm" onClick={runDiscover}>
                  <IconBolt size={12} />
                  Discover models
                </Button>
              }
            />
          </div>
        )}

        {models.data && models.data.length > 0 && (
          <table className="w-full border-collapse text-[12px]">
            <thead className="sticky top-0 z-10 bg-surface">
              <tr className="border-b border-hairline text-left text-[10px] uppercase tracking-[0.14em] text-faint">
                <th className="px-4 py-2 font-medium">status</th>
                <th className="px-2 py-2 font-medium">model</th>
                <th className="px-2 py-2 font-medium">provider</th>
                <th className="px-2 py-2 font-medium">context</th>
                <th className="px-2 py-2 font-medium">modalities</th>
                <th className="px-2 py-2 font-medium">capabilities</th>
                <th className="px-2 py-2 font-medium">latency ema</th>
                <th className="px-2 py-2 font-medium">source</th>
              </tr>
            </thead>
            <tbody>
              {models.data.map((m) => (
                <tr key={m.id} className="border-b border-hairline transition-colors hover:bg-white/[0.02]">
                  <td className="px-4 py-2">
                    <span className="flex items-center gap-1.5">
                      <StatusDot status={m.status} />
                      <span className="text-[11px] capitalize text-muted">{m.status}</span>
                    </span>
                  </td>
                  <td className="px-2 py-2">
                    <span className="font-technical block truncate text-ink" title={m.id}>
                      {m.id}
                    </span>
                    <span className="block truncate text-[11px] text-faint">{m.display_name}</span>
                  </td>
                  <td className="px-2 py-2 text-muted">{m.provider}</td>
                  <td className="px-2 py-2 font-technical text-muted">{fmtContextLen(m.context_length)}</td>
                  <td className="px-2 py-2">
                    <span className="flex flex-wrap gap-1">
                      {m.modalities.map((mod) => (
                        <Chip key={mod} tone="mono">
                          {mod}
                        </Chip>
                      ))}
                    </span>
                  </td>
                  <td className="px-2 py-2">
                    <span className="flex flex-wrap gap-1">
                      <CapChip label="tools" on={m.supports_tools} />
                      <CapChip label="vision" on={m.supports_vision} />
                      <CapChip label="reason" on={m.supports_reasoning} />
                    </span>
                  </td>
                  <td className="px-2 py-2 font-technical text-muted">
                    {fmtLatency(m.latency_ms_ema)}
                    {m.failure_count > 0 && (
                      <span className="ml-1 text-bad" title={`${m.failure_count} recent failures`}>
                        ✕{m.failure_count}
                      </span>
                    )}
                  </td>
                  <td className="px-2 py-2">
                    <Chip tone="mono" title={`discovered ${fmtRelative(m.discovered_at)}`}>
                      {m.source}
                    </Chip>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* route explainer modal */}
      <Modal
        open={routerOpen}
        onClose={() => setRouterOpen(false)}
        title="Route explainer"
        subtitle="Ask the router what it would pick, and why — no execution."
        width={520}
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setRouterOpen(false)}>
              Close
            </Button>
            <Button variant="primary" size="sm" onClick={runExplain} disabled={explaining}>
              {explaining ? "Asking…" : "Explain route"}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <Field label="task type">
              <Select
                value={req.task_type}
                onChange={(e) => setReq((r) => ({ ...r, task_type: e.target.value }))}
              >
                {TASK_TYPES.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="complexity">
              <Select
                value={req.complexity}
                onChange={(e) => setReq((r) => ({ ...r, complexity: e.target.value }))}
              >
                <option value="low">low</option>
                <option value="medium">medium</option>
                <option value="high">high</option>
              </Select>
            </Field>
          </div>
          <div className="flex flex-wrap gap-3">
            {(
              [
                ["needs_tools", "tools"],
                ["needs_vision", "vision"],
                ["needs_reasoning", "reasoning"],
              ] as const
            ).map(([key, label]) => (
              <label key={key} className="flex items-center gap-1.5 text-[12px] text-muted">
                <input
                  type="checkbox"
                  checked={Boolean(req[key])}
                  onChange={(e) => setReq((r) => ({ ...r, [key]: e.target.checked }))}
                  className="accent-[var(--color-accent)]"
                />
                {label}
              </label>
            ))}
          </div>
          <Field label="context estimate (tokens)">
            <TextInput
              type="number"
              value={req.context_estimate ?? 0}
              onChange={(e) => setReq((r) => ({ ...r, context_estimate: Number(e.target.value) || 0 }))}
            />
          </Field>

          {explainError && (
            <ErrorState
              error={new Error(explainError)}
              title="Router did not answer"
              onRetry={runExplain}
            />
          )}
          {decision && (
            <div className="space-y-2 rounded-md border border-accent-line bg-accent-soft/50 p-3">
              <div className="flex items-center gap-2">
                <IconBolt size={13} className="text-accent" />
                <span className="font-technical text-[13px] text-ink">{decision.model}</span>
                <Chip tone="mono">{decision.provider}</Chip>
                <Chip tone="default">policy: {decision.policy ?? "default"}</Chip>
              </div>
              <p className="text-[12px] leading-relaxed text-muted">{decision.reason}</p>
              {decision.alternatives && decision.alternatives.length > 0 && (
                <div>
                  <p className="mb-1 text-[10px] uppercase tracking-wide text-faint">alternatives</p>
                  <div className="flex flex-wrap gap-1">
                    {decision.alternatives.map((a) => (
                      <Chip key={a} tone="mono">
                        {a}
                      </Chip>
                    ))}
                  </div>
                </div>
              )}
              <pre className="overflow-auto rounded-xs border border-hairline bg-bg p-2 font-technical text-[10px] text-faint">
                {prettyJson(decision)}
              </pre>
            </div>
          )}
        </div>
      </Modal>
    </div>
  );
}