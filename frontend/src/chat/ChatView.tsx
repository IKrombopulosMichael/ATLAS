/**
 * Chat view — the demo path.
 * History from REST (/api/conversations/{id}/messages), live tokens from the
 * /ws/chat/{conversation_id} stream, approvals resolved inline, tool cards
 * collapsible, cancel while streaming, jump-to-latest on scroll-up.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import clsx from "clsx";
import { fmtDuration, fmtLatency } from "../lib/format";
import { Button, Chip, EmptyState, Skeleton, Tooltip } from "../components/ui";
import { StatusDot } from "../components/StatusDot";
import { IconArrowRight, IconDeny, IconCheck } from "../components/icons";
import { MessageRow } from "./MessageRow";
import { ToolCallCard } from "./ToolCallCard";
import { Composer, type AttachmentMeta } from "./Composer";
import { useChat } from "../state/ChatProvider";
import { useApp } from "../state/AppProvider";
import type { StreamState } from "../lib/types";

const EXAMPLE_PROMPTS = [
  {
    label: "Explain the router",
    prompt:
      "How does the model router pick a model when I ask a coding question with tools available? Walk me through the weights.",
  },
  {
    label: "Run a task",
    prompt:
      "Decompose this objective: 'Audit the frontend API client against docs/API_CONTRACT.md and list mismatches.'",
  },
  {
    label: "Check memory",
    prompt: "What do you remember about the ATLAS permission tiers? Show me the evidence.",
  },
];

function LiveBubble({ stream }: { stream: StreamState }) {
  const {
    text,
    reasoning,
    toolCalls,
    approvals,
    model,
    status,
    tokensIn,
    tokensOut,
    startedAt,
  } = stream;
  const elapsed = Date.now() - startedAt;
  const { resolveApproval } = useChat();

  return (
    <article className="flex gap-2.5">
      <span className="mt-1 w-1 shrink-0 self-stretch rounded-full bg-accent" />
      <div className="min-w-0 flex-1 rounded-md border border-hairline bg-surface px-3 py-2.5">
        <div className="mb-1.5 flex items-center gap-2">
          <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-accent">
            atlas
          </span>
          <StatusDot status={status === "error" ? "error" : "running"} />
          <span className="font-technical text-[10px] text-faint">
            {status} · {fmtDuration(elapsed)}
          </span>
        </div>

        {reasoning && (
          <p className="mb-2 font-technical text-[11px] leading-relaxed whitespace-pre-wrap text-faint">
            {reasoning}
          </p>
        )}

        <p
          className={clsx(
            "text-[13px] leading-relaxed whitespace-pre-wrap",
            text ? "text-ink stream-caret" : "italic text-faint",
          )}
        >
          {text || "waiting for first token…"}
        </p>

        {toolCalls.length > 0 && (
          <div className="mt-2 space-y-1.5">
            {toolCalls.map((tc) => (
              <ToolCallCard
                key={tc.key}
                name={tc.tool}
                args={tc.arguments}
                permission={tc.permission}
                status={tc.status}
                summary={tc.summary}
              />
            ))}
          </div>
        )}

        {approvals.length > 0 && (
          <div className="mt-2 space-y-1.5">
            {approvals.map((a) => (
              <div
                key={a.approval_id}
                className={clsx(
                  "rounded-md border p-2.5",
                  a.resolved === "allowed"
                    ? "border-ok/40 bg-ok-soft/50"
                    : a.resolved === "denied"
                      ? "border-bad/40 bg-bad-soft/50"
                      : "border-warn/40 bg-warn-soft/50",
                )}
              >
                <div className="mb-1 flex items-center gap-2">
                  <span className="text-[11px] font-semibold uppercase tracking-wide text-warn">
                    approval required
                  </span>
                  <Chip tone="mono">{a.tool}</Chip>
                  <span className="font-technical text-[10px] text-faint">{a.approval_id}</span>
                </div>
                <pre className="mb-2 max-h-40 overflow-auto rounded-xs border border-hairline bg-bg p-2 font-technical text-[11px] leading-relaxed whitespace-pre-wrap text-muted">
                  {a.preview || "(no preview provided)"}
                </pre>
                {a.resolved == null ? (
                  <div className="flex gap-2">
                    <Button
                      variant="primary"
                      size="sm"
                      onClick={() => void resolveApproval(a.approval_id, true)}
                    >
                      <IconCheck size={12} />
                      Allow
                    </Button>
                    <Button
                      variant="danger"
                      size="sm"
                      onClick={() => void resolveApproval(a.approval_id, false)}
                    >
                      <IconDeny size={12} />
                      Deny
                    </Button>
                  </div>
                ) : (
                  <p
                    className={clsx(
                      "text-[12px] font-medium",
                      a.resolved === "allowed" ? "text-ok" : "text-bad",
                    )}
                  >
                    {a.resolved === "allowed" ? "Allowed — sent to the tool." : "Denied — the call was refused."}
                  </p>
                )}
              </div>
            ))}
          </div>
        )}

        {model && (
          <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-hairline pt-1.5">
            <Chip tone="accent">
              <span className="font-technical">{model}</span>
            </Chip>
            <Chip tone="mono">
              {tokensIn} in · {tokensOut} out
            </Chip>
          </div>
        )}
      </div>
    </article>
  );
}

export function ChatView() {
  const { conversationId } = useParams();
  const [compact, setCompact] = useState(
    () => typeof window !== "undefined" && window.matchMedia("(max-width: 1180px)").matches,
  );

  useEffect(() => {
    const mq = window.matchMedia("(max-width: 1180px)");
    const apply = () => setCompact(mq.matches);
    apply();
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, []);
  const navigate = useNavigate();
  const {
    conversations,
    messagesFor,
    messagesLoadingFor,
    loadMessages,
    stream,
    send,
    cancel,
    createConversation,
    routeDecision,
    routeError,
    refreshRouteDecision,
  } = useChat();
  const { demoMode, backendUp, enableDemo, health } = useApp();

  const messages = messagesFor(conversationId ?? null);
  const loadingMsgs = messagesLoadingFor(conversationId ?? null);
  const activeConv = conversations?.find((c) => c.id === conversationId) ?? null;
  const useDemo = demoMode && !backendUp;

  const scrollRef = useRef<HTMLDivElement>(null);
  const [pinned, setPinned] = useState(true);
  const [draft, setDraft] = useState("");

  useEffect(() => {
    if (conversationId) void loadMessages(conversationId);
  }, [conversationId, loadMessages]);

  useEffect(() => {
    if (!useDemo) void refreshRouteDecision();
  }, [refreshRouteDecision, useDemo]);

  // auto-scroll to latest while pinned to bottom
  const lastLen = messages.length;
  const streamLen = stream?.text.length ?? 0;
  const streamTools = stream?.toolCalls.length ?? 0;
  useEffect(() => {
    if (!pinned) return;
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lastLen, streamLen, streamTools, pinned]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
    setPinned(dist < 90);
  };

  const jumpToLatest = () => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
    setPinned(true);
  };

  const handleSend = async (content: string, attachments: AttachmentMeta[]) => {
    let id = conversationId ?? null;
    if (!id) {
      try {
        const conv = await createConversation();
        id = conv.id;
        navigate(`/chat/${id}`);
      } catch (e) {
        return; // conversation list error is surfaced by the sidebar
      }
    }
    await send(id, content, attachments);
  };

  const showStream = stream != null && stream.conversationId === conversationId;
  const streaming = showStream && stream!.active;
  const isEmpty = messages.length === 0 && !showStream && !loadingMsgs;
  const busyLabel = useMemo(
    () => (streaming ? "Streaming — click stop to cancel" : "Ready"),
    [streaming],
  );

  return (
    <div className="flex h-full flex-col">
      {/* header */}
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-hairline px-4">
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-[13px] font-medium text-ink">
            {activeConv?.title ?? (conversationId ? "Conversation" : "New conversation")}
          </h1>
          {activeConv && (
            <p className="font-technical truncate text-[10px] text-faint">
              {activeConv.id} · {busyLabel}
            </p>
          )}
        </div>
        {lastAssistantLatency(messages) != null && (
          <Chip tone="mono">last: {fmtLatency(lastAssistantLatency(messages))}</Chip>
        )}
        {routeDecision && (
          <Tooltip content={routeDecision.reason}>
            <Chip tone="accent" className="cursor-help">
              routed: <span className="font-technical">{routeDecision.model}</span>
            </Chip>
          </Tooltip>
        )}
        {health != null && (
          <Tooltip content={`backend v${health.version} · ${health.providers} providers · ${health.models_count} models`}>
            <Chip tone="mono" className="cursor-help">
              v{health.version}
            </Chip>
          </Tooltip>
        )}
      </header>

      {/* message list */}
      <div className="relative flex-1 overflow-hidden">
        <div
          ref={scrollRef}
          onScroll={onScroll}
          className="h-full overflow-y-auto px-4 py-4"
        >
          <div className="mx-auto max-w-[820px] space-y-3.5">
            {loadingMsgs && messages.length === 0 && (
              <div className="space-y-3">
                {[0, 1, 2].map((i) => (
                  <div key={i} className="space-y-2 rounded-md border border-hairline p-3">
                    <Skeleton className="w-24" />
                    <Skeleton className="h-3 w-full" />
                    <Skeleton className="h-3 w-4/5" />
                  </div>
                ))}
              </div>
            )}

            {messages.map((m) => (
              <MessageRow key={m.id} msg={m} />
            ))}

            {showStream && <LiveBubble stream={stream!} />}

            {/* empty states */}
            {isEmpty && !conversationId && (
              <div className="py-6">
                <EmptyState
                  title="No conversation selected"
                  hint="Pick one from the sidebar or start a new one. ATLAS routes each message to a model and streams the reply over /ws."
                  action={
                    <div className="flex gap-2">
                      <Button
                        variant="primary"
                        size="sm"
                        onClick={async () => {
                          try {
                            const conv = await createConversation();
                            navigate(`/chat/${conv.id}`);
                          } catch {
                            /* sidebar shows the error */
                          }
                        }}
                      >
                        New conversation
                      </Button>
                      {!backendUp && !demoMode && (
                        <Button variant="ghost" size="sm" onClick={enableDemo}>
                          Enable demo data
                        </Button>
                      )}
                    </div>
                  }
                />
              </div>
            )}

            {isEmpty && conversationId && (
              <div className="grid-bg rounded-md border border-hairline p-6">
                <h2 className="text-sm font-semibold text-ink">
                  ATLAS is a control room, not a chatbot.
                </h2>
                <p className="mt-1.5 max-w-2xl text-[13px] leading-relaxed text-muted">
                  Each message is routed by the model router (capability → latency EMA → failure
                  penalty). Tools run under four permission tiers — auto tools freely, workspace
                  reversibly, sensitive with your approval, never when denied. Everything is
                  audited, and claims it keeps are stored with epistemic status and evidence.
                </p>
                <div className="mt-4 flex flex-wrap gap-2">
                  {EXAMPLE_PROMPTS.map((ex) => (
                    <Button
                      key={ex.label}
                      variant="ghost"
                      size="sm"
                      onClick={() => setDraft(ex.prompt)}
                    >
                      {ex.label}
                      <IconArrowRight size={11} />
                    </Button>
                  ))}
                </div>
                <p className="mt-4 font-technical text-[11px] text-faint">
                  stream frames: start → delta* → tool_call/tool_result* → approval_required? →
                  task_update? → usage → done|error
                </p>
              </div>
            )}
          </div>
        </div>

        {/* jump to latest */}
        {!pinned && (
          <div className="pointer-events-none absolute bottom-4 left-0 right-0 flex justify-center">
            <Button
              variant="primary"
              size="sm"
              className="pointer-events-auto shadow-lg"
              onClick={jumpToLatest}
            >
              ↓ jump to latest
            </Button>
          </div>
        )}
      </div>

      {/* composer */}
      <Composer
        compact={compact}
        streaming={Boolean(streaming)}
        value={draft}
        onValueChange={setDraft}
        onCancel={() => void cancel()}
        onSend={(content, attachments) => void handleSend(content, attachments)}
        routeModel={routeDecision?.model ?? (useDemo ? "nous/hermes-4-405b (dev mock)" : null)}
        routeReason={routeDecision?.reason ?? (useDemo ? "dev-mock route" : null)}
        routeError={routeError}
      />
    </div>
  );
}

function lastAssistantLatency(messages: { role: string; latency_ms?: number | null }[]): number | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role === "assistant" && m.latency_ms != null) return m.latency_ms;
  }
  return null;
}