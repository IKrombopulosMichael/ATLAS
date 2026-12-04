/**
 * Conversation sidebar — list, pin, inline rename, delete (two-step), new.
 * Visible on chat routes. Data comes from ChatProvider (REST-backed, with a
 * dev-mock fallback when the backend is unreachable).
 */
import { useNavigate } from "react-router-dom";
import { useEffect, useState } from "react";
import clsx from "clsx";
import { fmtRelative } from "../lib/format";
import {
  Button,
  Chip,
  EmptyState,
  ErrorState,
  IconButton,
  Skeleton,
} from "../components/ui";
import {
  IconEdit,
  IconPin,
  IconPinned,
  IconPlus,
  IconTrash,
} from "../components/icons";
import { useApp } from "../state/AppProvider";
import { useChat } from "../state/ChatProvider";

export function ConversationSidebar({ activeId }: { activeId: string | null }) {
  const {
    conversations,
    convLoading,
    convError,
    createConversation,
    renameConversation,
    setPinned,
    removeConversation,
  } = useChat();
  const { demoMode, enableDemo } = useApp();
  const navigate = useNavigate();
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setConfirmDeleteId(null);
    setRenamingId(null);
  }, [activeId]);

  const sorted = conversations
    ? [...conversations].sort((a, b) => {
        if (a.pinned !== b.pinned) return a.pinned ? -1 : 1;
        return (b.updated_at ?? "").localeCompare(a.updated_at ?? "");
      })
    : [];

  const handleNew = async () => {
    setBusy(true);
    try {
      const conv = await createConversation();
      navigate(`/chat/${conv.id}`);
    } catch (e) {
      // error surfaces via toast-free console; parent views show toasts
      console.error(e);
    } finally {
      setBusy(false);
    }
  };

  const commitRename = async (id: string) => {
    const title = renameValue.trim();
    setRenamingId(null);
    if (title) {
      try {
        await renameConversation(id, title);
      } catch (e) {
        console.error(e);
      }
    }
  };

  const handleDelete = async (id: string) => {
    if (confirmDeleteId !== id) {
      setConfirmDeleteId(id);
      return;
    }
    try {
      await removeConversation(id);
      if (activeId === id) navigate("/chat");
    } catch (e) {
      console.error(e);
    } finally {
      setConfirmDeleteId(null);
    }
  };

  return (
    <aside className="flex w-[264px] shrink-0 flex-col border-r border-hairline bg-surface">
      <div className="flex h-12 items-center justify-between border-b border-hairline px-3">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.18em] text-faint">
          Conversations
        </h2>
        <Button variant="primary" size="sm" onClick={handleNew} disabled={busy}>
          <IconPlus size={12} />
          New
        </Button>
      </div>

      <div className="flex-1 overflow-y-auto p-2">
        {convLoading && sorted.length === 0 && (
          <div className="space-y-2 p-1">
            {[0, 1, 2, 3].map((i) => (
              <div key={i} className="space-y-1.5 rounded-md border border-hairline p-2.5">
                <Skeleton className="w-3/4" />
                <Skeleton className="h-2 w-1/3" />
              </div>
            ))}
          </div>
        )}

        {!convLoading && convError != null && (
          <div className="p-1">
            <ErrorState
              error={convError}
              onRetry={() => window.location.reload()}
              retryLabel="Reload"
              title="Could not list conversations"
              action={
                convError instanceof Error && !demoMode ? (
                  <Button variant="ghost" size="sm" onClick={enableDemo}>
                    Load demo data
                  </Button>
                ) : undefined
              }
            />
          </div>
        )}

        {!convLoading && !convError && sorted.length === 0 && (
          <EmptyState
            className="border-none"
            title="No conversations yet"
            hint="Start one with the New button. Anything you send here is routed by the ATLAS model router and streamed back over /ws."
            action={
              <Button variant="primary" size="sm" onClick={handleNew}>
                <IconPlus size={12} />
                New conversation
              </Button>
            }
          />
        )}

        <div className="space-y-1">
          {sorted.map((c) => {
            const isActive = c.id === activeId;
            const isRenaming = renamingId === c.id;
            const isConfirming = confirmDeleteId === c.id;
            return (
              <div
                key={c.id}
                onClick={() => navigate(`/chat/${c.id}`)}
                className={clsx(
                  "group cursor-pointer rounded-md border px-2.5 py-2 transition-colors",
                  isActive
                    ? "border-accent-line bg-accent-soft/60"
                    : "border-hairline hover:bg-white/[0.04]",
                )}
              >
                <div className="flex items-start gap-1.5">
                  {c.pinned && (
                    <span className="mt-[3px] text-accent" title="Pinned">
                      <IconPinned size={11} />
                    </span>
                  )}
                  <div className="min-w-0 flex-1">
                    {isRenaming ? (
                      <input
                        autoFocus
                        value={renameValue}
                        onChange={(e) => setRenameValue(e.target.value)}
                        onClick={(e) => e.stopPropagation()}
                        onBlur={() => commitRename(c.id)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") void commitRename(c.id);
                          if (e.key === "Escape") setRenamingId(null);
                        }}
                        className="w-full rounded-xs border border-accent-line bg-bg px-1.5 py-0.5 text-[13px] text-ink focus:outline-none"
                      />
                    ) : (
                      <p
                        className={clsx(
                          "truncate text-[13px]",
                          isActive ? "text-ink" : "text-muted",
                        )}
                      >
                        {c.title}
                      </p>
                    )}
                    <p className="mt-0.5 font-technical text-[10px] text-faint">
                      {c.id.slice(0, 12)}
                      {c.updated_at && ` · ${fmtRelative(c.updated_at)}`}
                    </p>
                  </div>

                  <div
                    className={clsx(
                      "flex shrink-0 items-center gap-0.5",
                      isConfirming ? "opacity-100" : "opacity-0 group-hover:opacity-100",
                    )}
                    onClick={(e) => e.stopPropagation()}
                  >
                    <IconButton
                      label={c.pinned ? "Unpin" : "Pin"}
                      variant="subtle"
                      className="!h-6 !w-6"
                      onClick={() => setPinned(c.id, !c.pinned)}
                    >
                      {c.pinned ? <IconPin size={12} className="text-accent" /> : <IconPin size={12} />}
                    </IconButton>
                    <IconButton
                      label="Rename"
                      variant="subtle"
                      className="!h-6 !w-6"
                      onClick={() => {
                        setRenamingId(c.id);
                        setRenameValue(c.title);
                      }}
                    >
                      <IconEdit size={12} />
                    </IconButton>
                    <IconButton
                      label={isConfirming ? "Confirm delete" : "Delete"}
                      variant={isConfirming ? "danger" : "subtle"}
                      className="!h-6 !w-6"
                      onClick={() => handleDelete(c.id)}
                    >
                      {isConfirming ? (
                        <span className="text-[9px] font-bold">DEL?</span>
                      ) : (
                        <IconTrash size={12} />
                      )}
                    </IconButton>
                  </div>
                </div>
                {isConfirming && (
                  <p className="mt-1.5 text-[11px] text-bad">
                    Click delete again to confirm — messages are deleted with it.
                  </p>
                )}
              </div>
            );
          })}
        </div>
      </div>

      <div className="border-t border-hairline px-3 py-2">
        <p className="text-[10px] leading-relaxed text-faint">
          Storage: SQLite (WAL) · contract{" "}
          <Chip tone="mono" className="align-middle">
            docs/API_CONTRACT.md
          </Chip>
        </p>
      </div>
    </aside>
  );
}