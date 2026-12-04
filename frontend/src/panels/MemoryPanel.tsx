/**
 * Memory panel — searchable claims with epistemic-status badges + evidence
 * links, create / edit / soft-delete dialogs. Five categories per D4.
 */
import { useState } from "react";
import clsx from "clsx";
import { fmtConfidence, fmtRelative, truncate } from "../lib/format";
import {
  Button,
  Chip,
  EmptyState,
  ErrorState,
  Field,
  Modal,
  Select,
  Skeleton,
  TextArea,
  TextInput,
} from "../components/ui";
import { DemoRibbon } from "../components/DemoRibbon";
import { IconLink, IconPlus, IconSearch } from "../components/icons";
import { api } from "../lib/api";
import { useResource } from "../lib/useResource";
import { demoEvidence, demoMemories } from "../lib/mock";
import { useToast } from "../state/ToastProvider";
import type {
  EpistemicStatus,
  EvidenceLink,
  MemoryCategory,
  MemoryDraft,
  MemoryItem,
} from "../lib/types";

const CATEGORIES: MemoryCategory[] = ["working", "episodic", "semantic", "procedural", "project"];

const EPISTEMIC_STATUSES: EpistemicStatus[] = [
  "fact",
  "verified",
  "source_attributed",
  "user_provided",
  "inference",
  "hypothesis",
  "speculation",
  "unknown",
];

const EPISTEMIC_TONE: Record<string, "ok" | "info" | "accent" | "warn" | "mono"> = {
  fact: "ok",
  verified: "ok",
  source_attributed: "info",
  user_provided: "accent",
  inference: "warn",
  hypothesis: "warn",
  speculation: "mono",
  unknown: "mono",
};

function EpistemicBadge({ status }: { status: string }) {
  return (
    <Chip tone={EPISTEMIC_TONE[status] ?? "mono"} title={`epistemic status: ${status}`}>
      <span className="h-1.5 w-1.5 rounded-full bg-current" />
      {status.replace(/_/g, " ")}
    </Chip>
  );
}

function emptyDraft(): MemoryDraft {
  return {
    category: "working",
    content: "",
    epistemic_status: "unknown",
    source: "",
    confidence: 0.5,
    tags: [],
  };
}

export function MemoryPanel() {
  const { push } = useToast();
  const [q, setQ] = useState("");
  const [category, setCategory] = useState("");
  const [status, setStatus] = useState("");
  const [editing, setEditing] = useState<MemoryItem | null>(null);
  const [creating, setCreating] = useState(false);
  const [draft, setDraft] = useState<MemoryDraft>(emptyDraft);
  const [tagsText, setTagsText] = useState("");
  const [saving, setSaving] = useState(false);
  const [evidenceFor, setEvidenceFor] = useState<Record<string, EvidenceLink[]>>({});
  const [evidenceLoading, setEvidenceLoading] = useState<string | null>(null);
  const [evidenceError, setEvidenceError] = useState<string | null>(null);

  const memories = useResource<MemoryItem[]>(
    () =>
      api.listMemories({
        q: q || undefined,
        category: category || undefined,
        status: (status as EpistemicStatus) || undefined,
        limit: 200,
      }),
    { demo: () => demoMemories, deps: [q, category, status] },
  );

  const parseTags = (text: string): string[] =>
    text
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);

  const openCreate = () => {
    setDraft(emptyDraft());
    setTagsText("");
    setCreating(true);
  };

  const openEdit = (m: MemoryItem) => {
    setEditing(m);
    setDraft({
      category: m.category,
      content: m.content,
      epistemic_status: m.epistemic_status,
      source: m.source ?? "",
      confidence: m.confidence,
      tags: m.tags,
    });
    setTagsText(m.tags.join(", "));
  };

  const saveCreate = async () => {
    setSaving(true);
    try {
      await api.createMemory({ ...draft, tags: parseTags(tagsText) });
      push("ok", "Memory stored", "Claim recorded with its epistemic status.");
      setCreating(false);
      memories.reload();
    } catch (e) {
      push("bad", "Could not store memory", (e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const saveEdit = async () => {
    if (!editing) return;
    setSaving(true);
    try {
      await api.updateMemory(editing.id, { ...draft, tags: parseTags(tagsText) });
      push("ok", "Memory updated", "Superseded claims are never silently overwritten.");
      setEditing(null);
      memories.reload();
    } catch (e) {
      push("bad", "Could not update memory", (e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const remove = async (m: MemoryItem) => {
    try {
      await api.deleteMemory(m.id);
      push("ok", "Memory deleted", "Soft delete — the claim is retained, not overwritten.");
      memories.reload();
    } catch (e) {
      push("bad", "Could not delete memory", (e as Error).message);
    }
  };

  const loadEvidence = async (id: string) => {
    if (evidenceFor[id]) return;
    setEvidenceLoading(id);
    setEvidenceError(null);
    try {
      const rows = await api.listEvidence(id);
      setEvidenceFor((e) => ({ ...e, [id]: rows }));
    } catch (e) {
      if (memories.isDemo) {
        setEvidenceFor((e) => ({ ...e, [id]: demoEvidence[id] ?? [] }));
      } else {
        setEvidenceError((e as Error).message);
      }
    } finally {
      setEvidenceLoading(null);
    }
  };

  const rows = memories.data ?? [];

  const dialog = creating ? (
    <Modal
      open
      onClose={() => setCreating(false)}
      title="Store memory"
      subtitle="Claims carry epistemic status + source. Claims can be superseded, never overwritten."
      width={520}
      footer={
        <>
          <Button variant="ghost" size="sm" onClick={() => setCreating(false)}>
            Cancel
          </Button>
          <Button variant="primary" size="sm" onClick={saveCreate} disabled={saving || !draft.content.trim()}>
            {saving ? "Storing…" : "Store"}
          </Button>
        </>
      }
    >
      <MemoryForm
        draft={draft}
        setDraft={setDraft}
        tagsText={tagsText}
        setTagsText={setTagsText}
      />
    </Modal>
  ) : editing ? (
    <Modal
      open
      onClose={() => setEditing(null)}
      title="Edit memory"
      subtitle={editing.id}
      width={520}
      footer={
        <>
          <Button variant="ghost" size="sm" onClick={() => setEditing(null)}>
            Cancel
          </Button>
          <Button variant="primary" size="sm" onClick={saveEdit} disabled={saving || !draft.content.trim()}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </>
      }
    >
      <MemoryForm
        draft={draft}
        setDraft={setDraft}
        tagsText={tagsText}
        setTagsText={setTagsText}
      />
    </Modal>
  ) : null;

  return (
    <div className="flex h-full flex-col">
      <header className="flex h-12 shrink-0 items-center gap-2 border-b border-hairline px-4">
        <div className="relative w-56">
          <IconSearch size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-faint" />
          <TextInput
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="search claims (FTS5)"
            className="!py-1 !pl-7"
          />
        </div>
        <Select value={category} onChange={(e) => setCategory(e.target.value)} className="!w-36 !py-1">
          <option value="">all categories</option>
          {CATEGORIES.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </Select>
        <Select value={status} onChange={(e) => setStatus(e.target.value)} className="!w-40 !py-1">
          <option value="">any epistemic status</option>
          {EPISTEMIC_STATUSES.map((s) => (
            <option key={s} value={s}>
              {s.replace(/_/g, " ")}
            </option>
          ))}
        </Select>
        <div className="flex-1" />
        <Button variant="primary" size="sm" onClick={openCreate}>
          <IconPlus size={12} />
          New memory
        </Button>
      </header>

      <DemoRibbon what="Memory panel" />

      <div className="flex-1 overflow-y-auto p-4">
        <div className="mx-auto max-w-[900px] space-y-2">
          {memories.loading && rows.length === 0 && (
            <div className="space-y-2">
              {[0, 1, 2, 3].map((i) => (
                <Skeleton key={i} className="h-20" />
              ))}
            </div>
          )}

          {memories.error != null && !memories.isDemo && (
            <ErrorState
              error={memories.error}
              onRetry={memories.reload}
              title="Could not read memory store"
              action={
                memories.hasDemo ? (
                  <Button variant="ghost" size="sm" onClick={memories.loadDemo}>
                    Load demo memories
                  </Button>
                ) : undefined
              }
            />
          )}

          {!memories.loading && rows.length === 0 && !memories.error && (
            <EmptyState
              title={q || category || status ? "No claims match" : "Memory is empty"}
              hint={
                q || category || status
                  ? "Try a broader query — retrieval is FTS5 over content + tags."
                  : "Nothing stored yet. Every claim ATLAS keeps carries epistemic status and evidence."
              }
            />
          )}

          {rows.map((m) => (
            <article key={m.id} className="rounded-md border border-hairline bg-surface p-3">
              <div className="flex items-start gap-2">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Chip tone="accent">{m.category}</Chip>
                    <EpistemicBadge status={m.epistemic_status} />
                    {m.superseded_by && <Chip tone="warn">superseded → {truncate(m.superseded_by, 10)}</Chip>}
                    {m.deleted && <Chip tone="bad">deleted</Chip>}
                  </div>
                  <p className="mt-1.5 text-[13px] leading-relaxed whitespace-pre-wrap text-ink">
                    {m.content}
                  </p>
                  <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-faint">
                    {m.source && (
                      <span className="font-technical truncate" title={m.source}>
                        src: {m.source}
                      </span>
                    )}
                    <span className="flex items-center gap-1">
                      confidence
                      <span className="inline-block h-1 w-12 overflow-hidden rounded-full bg-white/10">
                        <span
                          className="block h-full rounded-full bg-accent"
                          style={{ width: `${Math.round(m.confidence * 100)}%` }}
                        />
                      </span>
                      <span className="font-technical">{fmtConfidence(m.confidence)}</span>
                    </span>
                    <span title={m.updated_at}>upd {fmtRelative(m.updated_at)}</span>
                    <span className="font-technical">{truncate(m.id, 12)}</span>
                  </div>
                  {m.tags.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      {m.tags.map((t) => (
                        <Chip key={t} tone="mono">
                          #{t}
                        </Chip>
                      ))}
                    </div>
                  )}

                  {/* evidence */}
                  <div className="mt-2">
                    <button
                      className="flex items-center gap-1 text-[11px] text-accent hover:underline"
                      onClick={() => void loadEvidence(m.id)}
                    >
                      <IconLink size={11} />
                      evidence
                      {evidenceFor[m.id] ? ` (${evidenceFor[m.id].length})` : ""}
                      {evidenceLoading === m.id ? " …" : ""}
                    </button>
                    {evidenceFor[m.id] && (
                      <ul className="mt-1.5 space-y-1">
                        {evidenceFor[m.id].length === 0 && (
                          <li className="text-[11px] italic text-faint">no evidence links</li>
                        )}
                        {evidenceFor[m.id].map((ev) => (
                          <li key={ev.id} className="rounded-xs border border-hairline bg-bg p-2">
                            <div className="flex items-center gap-2">
                              <Chip tone="mono">{ev.source_type}</Chip>
                              <span className="font-technical truncate text-[11px] text-muted">
                                {ev.source_ref}
                              </span>
                            </div>
                            {ev.quote && (
                              <p className="mt-1 font-technical text-[11px] leading-relaxed text-faint">
                                “{ev.quote}”
                              </p>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>

                <div className="flex shrink-0 flex-col gap-1">
                  <Button variant="subtle" size="sm" onClick={() => openEdit(m)}>
                    Edit
                  </Button>
                  <Button variant="danger" size="sm" onClick={() => void remove(m)}>
                    Delete
                  </Button>
                </div>
              </div>
            </article>
          ))}
        </div>
      </div>

      {dialog}

      {evidenceError && (
        <p className="border-t border-hairline px-4 py-1.5 text-[11px] text-bad">{evidenceError}</p>
      )}
    </div>
  );
}

function MemoryForm({
  draft,
  setDraft,
  tagsText,
  setTagsText,
}: {
  draft: MemoryDraft;
  setDraft: (d: MemoryDraft) => void;
  tagsText: string;
  setTagsText: (t: string) => void;
}) {
  return (
    <div className="space-y-3">
      <Field label="category">
        <Select
          value={draft.category}
          onChange={(e) => setDraft({ ...draft, category: e.target.value })}
        >
          {CATEGORIES.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </Select>
      </Field>
      <Field label="content">
        <TextArea
          value={draft.content}
          onChange={(e) => setDraft({ ...draft, content: e.target.value })}
          rows={4}
          placeholder="The claim, stated precisely."
        />
      </Field>
      <Field label="epistemic status" hint="How does ATLAS know this?">
        <Select
          value={draft.epistemic_status}
          onChange={(e) => setDraft({ ...draft, epistemic_status: e.target.value })}
        >
          {EPISTEMIC_STATUSES.map((s) => (
            <option key={s} value={s}>
              {s.replace(/_/g, " ")}
            </option>
          ))}
        </Select>
      </Field>
      <Field label="source">
        <TextInput
          value={draft.source ?? ""}
          onChange={(e) => setDraft({ ...draft, source: e.target.value })}
          placeholder="docs/FILE.md#anchor, URL, or person + date"
        />
      </Field>
      <Field label={`confidence — ${fmtConfidence(draft.confidence)}`}>
        <input
          type="range"
          min={0}
          max={1}
          step={0.05}
          value={draft.confidence}
          onChange={(e) => setDraft({ ...draft, confidence: Number(e.target.value) })}
          className="w-full accent-[var(--color-accent)]"
        />
      </Field>
      <Field label="tags" hint="comma separated">
        <TextInput
          value={tagsText}
          onChange={(e) => setTagsText(e.target.value)}
          placeholder="router, coding, weights"
        />
      </Field>
      <p className={clsx("text-[11px] text-faint")}>
        Superseded claims get a new id; the old row keeps superseded_by.
      </p>
    </div>
  );
}