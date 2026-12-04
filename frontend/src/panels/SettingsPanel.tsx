/**
 * Settings panel — provider status by NAME only (never key values),
 * routing-weights JSON editor (PATCH merge), data-dir + system info.
 */
import { useEffect, useState } from "react";
import { prettyJson } from "../lib/format";
import {
  Button,
  Chip,
  ErrorState,
  Field,
  KVRow,
  SectionHeader,
  Select,
  Skeleton,
  TextArea,
  TextInput,
} from "../components/ui";
import { StatusDot } from "../components/StatusDot";
import { DemoRibbon } from "../components/DemoRibbon";
import { IconCheck } from "../components/icons";
import { api } from "../lib/api";
import { useResource } from "../lib/useResource";
import { demoProviders, demoSettings, demoSystemInspect } from "../lib/mock";
import { useToast } from "../state/ToastProvider";
import type { ProviderInfo, SettingsMap, SystemInspect } from "../lib/types";

const SETTINGS_KEYS = ["routing_weights", "route_weights", "weights"];

function pickWeightsKey(settings: SettingsMap): string | null {
  for (const k of SETTINGS_KEYS) {
    if (settings[k] != null && typeof settings[k] === "object") return k;
  }
  for (const k of Object.keys(settings)) {
    if (/rout|weight/i.test(k) && settings[k] != null && typeof settings[k] === "object") return k;
  }
  return null;
}

export function SettingsPanel() {
  const { push } = useToast();
  const providers = useResource<ProviderInfo[]>(() => api.providers(), {
    demo: () => demoProviders,
    deps: [],
  });
  const settings = useResource<SettingsMap>(() => api.getSettings(), {
    demo: () => demoSettings,
    deps: [],
  });
  const inspect = useResource<SystemInspect>(() => api.systemInspect(), {
    demo: () => demoSystemInspect,
    deps: [],
  });

  const [weightsKey, setWeightsKey] = useState<string | null>(null);
  const [weightsText, setWeightsText] = useState("");
  const [weightsError, setWeightsError] = useState<string | null>(null);
  const [savingWeights, setSavingWeights] = useState(false);

  const [checking, setChecking] = useState<string | null>(null);

  // add-provider form
  const [newName, setNewName] = useState("");
  const [newKind, setNewKind] = useState("openai_compatible");
  const [newBaseUrl, setNewBaseUrl] = useState("");
  const [newKeyEnv, setNewKeyEnv] = useState("");
  const [adding, setAdding] = useState(false);

  useEffect(() => {
    if (!settings.data) return;
    const key = pickWeightsKey(settings.data);
    const target = key ?? SETTINGS_KEYS[0];
    setWeightsKey(target);
    setWeightsText(prettyJson(key ? settings.data[key] : {}));
  }, [settings.data]);

  const runCheck = async (name: string) => {
    setChecking(name);
    try {
      const res = await api.checkProvider(name);
      push(res.status === "healthy" ? "ok" : "warn", `${name}: ${res.status}`, res.detail || undefined);
      providers.reload();
    } catch (e) {
      push("bad", `Check failed: ${name}`, (e as Error).message);
    } finally {
      setChecking(null);
    }
  };

  const addProvider = async () => {
    if (!newName.trim() || !newBaseUrl.trim()) return;
    setAdding(true);
    try {
      await api.addProvider({
        name: newName.trim(),
        kind: newKind,
        base_url: newBaseUrl.trim(),
        key_env: newKeyEnv.trim(),
      });
      push("ok", "Provider added", newName.trim());
      setNewName("");
      setNewBaseUrl("");
      setNewKeyEnv("");
      providers.reload();
    } catch (e) {
      push("bad", "Could not add provider", (e as Error).message);
    } finally {
      setAdding(false);
    }
  };

  const saveWeights = async () => {
    if (!weightsKey) return;
    setWeightsError(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(weightsText);
      if (parsed == null || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("weights must be a JSON object");
      }
    } catch (e) {
      setWeightsError((e as Error).message);
      return;
    }
    setSavingWeights(true);
    try {
      await api.patchSettings({ [weightsKey]: parsed });
      push("ok", "Settings merged", `PATCH /api/settings — ${weightsKey}`);
      settings.reload();
    } catch (e) {
      setWeightsError((e as Error).message);
    } finally {
      setSavingWeights(false);
    }
  };

  const s = settings.data;
  const dataDir = s && typeof s.data_dir === "string" ? s.data_dir : null;
  const dbPath = s && typeof s.db_path === "string" ? s.db_path : null;

  return (
    <div className="flex h-full flex-col">
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-hairline px-4">
        <SectionHeader title="Settings" hint="Providers, routing policy, data locations — keys by name only" />
        <div className="flex-1" />
        <Button variant="ghost" size="sm" onClick={inspect.reload}>
          Self-inspect
        </Button>
      </header>

      <DemoRibbon what="Settings panel" />

      <div className="flex-1 overflow-y-auto p-4">
        <div className="mx-auto grid max-w-[980px] grid-cols-1 gap-5 lg:grid-cols-2">
          {/* providers */}
          <section className="rounded-md border border-hairline bg-surface p-3">
            <SectionHeader title="Providers" hint="Key material is referenced by env var name — never displayed" />
            <div className="mt-2 space-y-1.5">
              {providers.loading && <Skeleton className="h-24" />}
              {providers.error != null && !providers.isDemo && (
                <ErrorState error={providers.error} onRetry={providers.reload} title="Provider status unavailable" />
              )}
              {(providers.data ?? []).map((p) => (
                <div
                  key={p.name}
                  className="flex items-center gap-2 rounded-xs border border-hairline bg-raised px-2.5 py-2"
                >
                  <StatusDot status={p.status} />
                  <div className="min-w-0 flex-1">
                    <p className="font-technical text-[12px] text-ink">{p.name}</p>
                    <p className="truncate text-[10px] text-faint">
                      {p.kind} · key env: {p.key_env || "—"} · {p.detail || ""}
                    </p>
                  </div>
                  <Button
                    variant="subtle"
                    size="sm"
                    disabled={checking === p.name}
                    onClick={() => void runCheck(p.name)}
                  >
                    {checking === p.name ? "…" : "check"}
                  </Button>
                </div>
              ))}
            </div>

            {/* add provider */}
            <div className="mt-3 border-t border-hairline pt-3">
              <p className="mb-2 text-[11px] uppercase tracking-wide text-faint">Add provider</p>
              <div className="grid grid-cols-2 gap-2">
                <Field label="name">
                  <TextInput value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="nvidia" />
                </Field>
                <Field label="kind">
                  <Select value={newKind} onChange={(e) => setNewKind(e.target.value)}>
                    <option value="openai_compatible">openai_compatible</option>
                    <option value="anthropic">anthropic</option>
                  </Select>
                </Field>
                <Field label="base url" className="col-span-2">
                  <TextInput
                    value={newBaseUrl}
                    onChange={(e) => setNewBaseUrl(e.target.value)}
                    placeholder="https://integrate.api.nvidia.com/v1"
                  />
                </Field>
                <Field
                  label="key env var name"
                  hint="The env var holding the key — ATLAS never stores or shows key values."
                  className="col-span-1"
                >
                  <TextInput
                    value={newKeyEnv}
                    onChange={(e) => setNewKeyEnv(e.target.value)}
                    placeholder="ATLAS_KEY_NVIDIA"
                  />
                </Field>
              </div>
              <Button
                variant="primary"
                size="sm"
                className="mt-2"
                disabled={adding || !newName.trim() || !newBaseUrl.trim()}
                onClick={addProvider}
              >
                <IconCheck size={12} />
                {adding ? "Adding…" : "Add provider"}
              </Button>
            </div>
          </section>

          {/* routing weights */}
          <section className="rounded-md border border-hairline bg-surface p-3">
            <SectionHeader
              title="Routing weights"
              hint="Merged into the settings map via PATCH — capability, latency, failure, cost."
            />
            <div className="mt-2">
              <p className="mb-1.5 font-technical text-[11px] text-faint">
                settings key: <span className="text-accent">{weightsKey ?? "—"}</span>
              </p>
              <TextArea
                value={weightsText}
                onChange={(e) => setWeightsText(e.target.value)}
                rows={9}
                spellCheck={false}
                className="font-technical !text-[12px]"
              />
              {weightsError && (
                <p className="mt-1.5 rounded-xs border border-bad/30 bg-bad-soft px-2 py-1 text-[11px] text-bad">
                  {weightsError}
                </p>
              )}
              <div className="mt-2 flex items-center gap-2">
                <Button variant="primary" size="sm" disabled={savingWeights} onClick={saveWeights}>
                  {savingWeights ? "Saving…" : "Merge weights"}
                </Button>
                <span className="font-technical text-[10px] text-faint">PATCH /api/settings</span>
              </div>
            </div>
          </section>

          {/* data + system */}
          <section className="rounded-md border border-hairline bg-surface p-3 lg:col-span-2">
            <SectionHeader title="Data & system" hint="Locations and module health" />
            <div className="mt-2 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
              <div className="rounded-xs border border-hairline bg-raised p-2.5">
                <KVRow k="data dir" v={dataDir ?? "unknown"} />
                <KVRow k="sqlite db" v={dbPath ?? "unknown"} />
                <KVRow k="journal" v="WAL" />
                <KVRow k="fts" v="fts5" />
              </div>
              <div className="rounded-xs border border-hairline bg-raised p-2.5">
                <KVRow k="atlas version" v={inspect.data?.version ?? "unknown"} />
                <KVRow k="providers" v={String(providers.data?.length ?? "—")} />
                <KVRow k="backend" v={providers.isDemo ? "dev mock" : "live"} />
              </div>
              <div className="rounded-xs border border-hairline bg-raised p-2.5">
                <p className="mb-1 text-[11px] uppercase tracking-wide text-faint">modules</p>
                {inspect.loading && <Skeleton className="h-4" />}
                {inspect.data?.modules != null && (
                  <div className="space-y-0.5">
                    {Object.entries(
                      typeof inspect.data.modules === "object" && !Array.isArray(inspect.data.modules)
                        ? (inspect.data.modules as Record<string, unknown>)
                        : Object.fromEntries(
                            (Array.isArray(inspect.data.modules) ? inspect.data.modules : []).map((m) => [
                              String(m),
                              "ok",
                            ]),
                          ),
                    ).map(([k, v]) => (
                      <div key={k} className="flex items-center justify-between gap-2">
                        <span className="font-technical text-[11px] text-muted">{k}</span>
                        <Chip tone="mono">{String(v)}</Chip>
                      </div>
                    ))}
                  </div>
                )}
                {inspect.error != null && !inspect.isDemo && (
                  <p className="text-[11px] text-faint">
                    /api/system/inspect unavailable — {inspect.error instanceof Error ? inspect.error.message : ""}
                  </p>
                )}
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}