/**
 * Chat state: conversations, message history, live WS streams, approvals,
 * inspector feed (live task + tool activity), and the routed-model chip.
 *
 * Streaming path: ChatSocket → ServerFrame union → reducer-ish updates.
 * Fallback path: if the socket never opens, POST /api/chat (non-streaming).
 * Demo path: user-opted-in scripted replay (clearly marked dev mock).
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ChatSocket, api } from "../lib/api";
import {
  demoConversations,
  demoMessages,
  scriptedChatStream,
} from "../lib/mock";
import type {
  Conversation,
  InspectorTask,
  InspectorToolEvent,
  RouteDecision,
  ServerFrame,
  StoredMessage,
  StreamState,
  StreamToolCall,
} from "../lib/types";
import { useApp } from "./AppProvider";
import { useToast } from "./ToastProvider";

type FinalizeReason = "done" | "error" | "cancelled";

interface ChatApi {
  conversations: Conversation[] | null;
  convLoading: boolean;
  convError: unknown;
  refreshConversations: () => Promise<void>;
  createConversation: (title?: string) => Promise<Conversation>;
  renameConversation: (id: string, title: string) => Promise<void>;
  setPinned: (id: string, pinned: boolean) => Promise<void>;
  removeConversation: (id: string) => Promise<void>;
  messagesFor: (convId: string | null) => StoredMessage[];
  messagesLoadingFor: (convId: string | null) => boolean;
  loadMessages: (convId: string) => Promise<void>;
  stream: StreamState | null;
  inspectorTask: InspectorTask | null;
  toolEvents: InspectorToolEvent[];
  routeDecision: RouteDecision | null;
  routeError: string | null;
  refreshRouteDecision: () => Promise<void>;
  send: (convId: string, content: string, attachments?: unknown[]) => Promise<void>;
  cancel: () => Promise<void>;
  resolveApproval: (approvalId: string, approved: boolean) => Promise<void>;
}

const ChatContext = createContext<ChatApi | null>(null);

const REST_FALLBACK_DELAY_MS = 2800;

function emptyStream(conversationId: string): StreamState {
  return {
    conversationId,
    messageId: null,
    model: null,
    text: "",
    reasoning: "",
    toolCalls: [],
    approvals: [],
    tokensIn: 0,
    tokensOut: 0,
    status: "connecting",
    startedAt: Date.now(),
    active: true,
  };
}

export function ChatProvider({ children }: { children: ReactNode }) {
  const { push } = useToast();
  const { demoMode, backendUp } = useApp();
  const useDemo = demoMode && !backendUp;

  const [conversations, setConversations] = useState<Conversation[] | null>(null);
  const [convLoading, setConvLoading] = useState(true);
  const [convError, setConvError] = useState<unknown>(null);
  const [messagesByConv, setMessagesByConv] = useState<Record<string, StoredMessage[]>>({});
  const [stream, setStream] = useState<StreamState | null>(null);
  const [inspectorTask, setInspectorTask] = useState<InspectorTask | null>(null);
  const [toolEvents, setToolEvents] = useState<InspectorToolEvent[]>([]);
  const [routeDecision, setRouteDecision] = useState<RouteDecision | null>(null);
  const [routeError, setRouteError] = useState<string | null>(null);

  const streamRef = useRef<StreamState | null>(null);
  const sockets = useRef<Map<string, ChatSocket>>(new Map());
  const activeSend = useRef<{ convId: string; token: number } | null>(null);
  const tokenRef = useRef(0);
  const fallbackTimer = useRef<number | null>(null);
  const loadedConvs = useRef<Set<string>>(new Set());
  const demoCancelled = useRef(false);
  const [messagesLoadingByConv, setMessagesLoadingByConv] = useState<Record<string, boolean>>({});

  const setStreamState = useCallback(
    (next: StreamState | null | ((prev: StreamState | null) => StreamState | null)) => {
      const value = typeof next === "function" ? next(streamRef.current) : next;
      streamRef.current = value;
      setStream(value);
    },
    [],
  );

  const appendMessage = useCallback((convId: string, msg: StoredMessage) => {
    setMessagesByConv((m) => ({ ...m, [convId]: [...(m[convId] ?? []), msg] }));
  }, []);

  /* ------------------------------------------------------------- frames */

  const finalizeStream = useCallback(
    (reason: FinalizeReason) => {
      const s = streamRef.current;
      if (fallbackTimer.current) {
        window.clearTimeout(fallbackTimer.current);
        fallbackTimer.current = null;
      }
      activeSend.current = null;
      if (!s) {
        setStreamState(null);
        return;
      }
      const ended = Date.now();
      const parts = s.model ? s.model.split("/") : [];
      const msg: StoredMessage = {
        id: s.messageId ?? `local-${ended}`,
        role: "assistant",
        content: s.text,
        model: s.model,
        provider: parts.length === 2 ? parts[0] : null,
        reasoning: s.reasoning || null,
        tool_calls:
          s.toolCalls.length > 0
            ? s.toolCalls.map((tc: StreamToolCall) => ({
                id: tc.key,
                name: tc.tool,
                arguments: tc.arguments,
              }))
            : null,
        tokens_in: s.tokensIn || undefined,
        tokens_out: s.tokensOut || undefined,
        latency_ms: ended - s.startedAt,
        status: reason === "done" ? "ok" : reason === "cancelled" ? "cancelled" : "error",
        error: s.error ?? null,
        created_at: new Date(ended).toISOString(),
      };
      if (msg.content || msg.tool_calls || reason !== "cancelled") {
        appendMessage(s.conversationId, msg);
      }
      setStreamState(null);
    },
    [appendMessage, setStreamState],
  );

  const applyFrame = useCallback(
    (frame: ServerFrame) => {
      const active = activeSend.current;
      if (!active) return;
      switch (frame.type) {
        case "start":
          setStreamState((s) =>
            s
              ? {
                  ...s,
                  messageId: frame.message_id,
                  model: frame.model,
                  status: s.status === "connecting" ? "streaming" : s.status,
                }
              : s,
          );
          break;
        case "delta":
          setStreamState((s) => (s ? { ...s, text: s.text + frame.text } : s));
          break;
        case "reasoning":
          setStreamState((s) => (s ? { ...s, reasoning: s.reasoning + frame.text } : s));
          break;
        case "tool_call": {
          const key = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
          setStreamState((s) =>
            s
              ? {
                  ...s,
                  toolCalls: [
                    ...s.toolCalls,
                    {
                      key,
                      tool: frame.tool,
                      arguments: frame.arguments ?? {},
                      permission: frame.permission,
                      status: "running",
                      startedAt: Date.now(),
                    },
                  ],
                }
              : s,
          );
          setToolEvents((e) =>
            [
              { key, tool: frame.tool, ok: null, permission: frame.permission, at: Date.now() },
              ...e,
            ].slice(0, 12),
          );
          break;
        }
        case "tool_result": {
          setStreamState((s) => {
            if (!s) return s;
            let matched = false;
            const toolCalls = s.toolCalls.map((tc) => {
              if (!matched && tc.tool === frame.tool && tc.status === "running") {
                matched = true;
                return {
                  ...tc,
                  status: frame.ok ? ("ok" as const) : ("error" as const),
                  summary: frame.summary,
                };
              }
              return tc;
            });
            return { ...s, toolCalls };
          });
          setToolEvents((e) =>
            [
              {
                key: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
                tool: frame.tool,
                ok: frame.ok,
                summary: frame.summary,
                at: Date.now(),
              },
              ...e,
            ].slice(0, 12),
          );
          break;
        }
        case "approval_required":
          setStreamState((s) =>
            s && !s.approvals.some((a) => a.approval_id === frame.approval_id)
              ? {
                  ...s,
                  approvals: [
                    ...s.approvals,
                    {
                      approval_id: frame.approval_id,
                      tool: frame.tool,
                      preview: frame.preview,
                      resolved: null,
                    },
                  ],
                }
              : s,
          );
          break;
        case "task_update":
          setInspectorTask({ task: frame.task, at: Date.now() });
          break;
        case "usage":
          setStreamState((s) =>
            s
              ? {
                  ...s,
                  tokensIn: s.tokensIn + (frame.usage?.input_tokens ?? 0),
                  tokensOut: s.tokensOut + (frame.usage?.output_tokens ?? 0),
                }
              : s,
          );
          break;
        case "done":
          finalizeStream("done");
          break;
        case "error":
          setStreamState((s) => (s ? { ...s, error: frame.error, status: "error" } : s));
          push("bad", "Stream error", frame.error);
          finalizeStream("error");
          break;
        default:
          break; // unknown frame type — forward-compat no-op
      }
    },
    [finalizeStream, push, setStreamState],
  );

  /* ----------------------------------------------------------- sockets */

  const getSocket = useCallback(
    (convId: string): ChatSocket => {
      let sock = sockets.current.get(convId);
      if (!sock) {
        sock = new ChatSocket(
          convId,
          (frame) => {
            const active = activeSend.current;
            if (!active || active.convId !== convId) return;
            applyFrame(frame);
          },
          (state) => {
            if (state === "reconnecting" && streamRef.current?.active) {
              push("warn", "Stream disconnected", "Reconnecting to /ws — your message may resume.");
            }
          },
        );
        sockets.current.set(convId, sock);
        sock.connect();
      }
      return sock;
    },
    [applyFrame, push],
  );

  /* ------------------------------------------------------ REST fallback */

  const restFallback = useCallback(
    async (convId: string, content: string, token: number) => {
      if (activeSend.current?.token !== token) return;
      activeSend.current = null;
      setStreamState(null);
      try {
        const msg = await api.chatPost({ conversation_id: convId, content });
        appendMessage(convId, msg);
        push("info", "REST fallback used", "WS stream unavailable — reply came via POST /api/chat.");
      } catch (e) {
        appendMessage(convId, {
          id: `err-${Date.now()}`,
          role: "assistant",
          content: "",
          status: "error",
          error: (e as Error).message,
          created_at: new Date().toISOString(),
        });
        push("bad", "Chat failed", (e as Error).message);
      }
    },
    [appendMessage, push, setStreamState],
  );

  /* ------------------------------------------------------------- demo */

  const runDemoStream = useCallback(
    async (convId: string, content: string) => {
      demoCancelled.current = false;
      setStreamState({ ...emptyStream(convId), status: "streaming", model: null });
      try {
        for await (const frame of scriptedChatStream(content)) {
          if (demoCancelled.current) break;
          applyFrame(frame);
        }
      } catch (e) {
        setStreamState((s) => (s ? { ...s, error: (e as Error).message, status: "error" } : s));
      }
      finalizeStream(demoCancelled.current ? "cancelled" : streamRef.current?.error ? "error" : "done");
    },
    [applyFrame, finalizeStream, setStreamState],
  );

  /* ------------------------------------------------------------- send */

  const send = useCallback(
    async (convId: string, content: string, attachments: unknown[] = []) => {
      const trimmed = content.trim();
      if (!trimmed || streamRef.current) return;
      const token = ++tokenRef.current;
      const startedAt = Date.now();
      activeSend.current = { convId, token };
      appendMessage(convId, {
        id: `local-user-${startedAt}`,
        role: "user",
        content: trimmed,
        status: "ok",
        created_at: new Date(startedAt).toISOString(),
      });
      setStreamState(emptyStream(convId));

      if (useDemo) {
        await runDemoStream(convId, trimmed);
        return;
      }

      const socket = getSocket(convId);
      socket.send({ type: "message", content: trimmed, attachments });
      if (fallbackTimer.current) window.clearTimeout(fallbackTimer.current);
      fallbackTimer.current = window.setTimeout(() => {
        const sock = sockets.current.get(convId);
        const opened = sock?.everOpened ?? false;
        if (activeSend.current?.token === token && !opened) {
          void restFallback(convId, trimmed, token);
        }
      }, REST_FALLBACK_DELAY_MS);
    },
    [appendMessage, getSocket, restFallback, runDemoStream, setStreamState, useDemo],
  );

  const cancel = useCallback(async () => {
    const s = streamRef.current;
    if (!s) return;
    if (useDemo) {
      demoCancelled.current = true;
    } else {
      const sock = sockets.current.get(s.conversationId);
      sock?.send({ type: "cancel" });
    }
    finalizeStream("cancelled");
  }, [finalizeStream, useDemo]);

  const resolveApproval = useCallback(
    async (approvalId: string, approved: boolean) => {
      const s = streamRef.current;
      if (s) {
        const sock = sockets.current.get(s.conversationId);
        sock?.send({ type: "approve", approval_id: approvalId, approved });
      } else {
        try {
          await api.resolveApproval(approvalId, approved);
        } catch (e) {
          push("bad", "Could not resolve approval", (e as Error).message);
        }
      }
      setStreamState((st) =>
        st
          ? {
              ...st,
              approvals: st.approvals.map((a) =>
                a.approval_id === approvalId
                  ? { ...a, resolved: approved ? "allowed" : "denied" }
                  : a,
              ),
            }
          : st,
      );
      push(approved ? "ok" : "warn", approved ? "Allowed" : "Denied", `Approval ${approvalId}`);
    },
    [push, setStreamState],
  );

  /* ---------------------------------------------------- conversations */

  const refreshConversations = useCallback(async () => {
    setConvLoading(true);
    if (useDemo) {
      setConversations(demoConversations);
      setConvError(null);
      setConvLoading(false);
      return;
    }
    try {
      const list = await api.listConversations();
      setConversations(
        list.map((c) => ({
          ...c,
          pinned: Boolean(c.pinned),
          created_at: c.created_at,
          updated_at: c.updated_at,
        })),
      );
      setConvError(null);
    } catch (e) {
      setConversations(null);
      setConvError(e);
    } finally {
      setConvLoading(false);
    }
  }, [useDemo]);

  useEffect(() => {
    void refreshConversations();
  }, [refreshConversations]);

  const loadMessages = useCallback(
    async (convId: string) => {
      if (loadedConvs.current.has(convId)) return;
      setMessagesLoadingByConv((m) => ({ ...m, [convId]: true }));
      if (useDemo) {
        setMessagesByConv((m) => ({ ...m, [convId]: demoMessages[convId] ?? [] }));
        loadedConvs.current.add(convId);
        setMessagesLoadingByConv((m) => ({ ...m, [convId]: false }));
        return;
      }
      try {
        const rows = await api.listMessages(convId);
        setMessagesByConv((m) => ({ ...m, [convId]: rows }));
        loadedConvs.current.add(convId);
      } catch (e) {
        push("bad", "Could not load messages", (e as Error).message);
      } finally {
        setMessagesLoadingByConv((m) => ({ ...m, [convId]: false }));
      }
    },
    [push, useDemo],
  );

  const createConversation = useCallback(
    async (title?: string): Promise<Conversation> => {
      if (useDemo) {
        const conv: Conversation = {
          id: `demo-new-${Date.now()}`,
          title: title ?? "New conversation",
          pinned: false,
          created_at: new Date().toISOString().replace("T", " ").slice(0, 19),
        };
        setConversations((cs) => [conv, ...(cs ?? [])]);
        setMessagesByConv((m) => ({ ...m, [conv.id]: [] }));
        loadedConvs.current.add(conv.id);
        return conv;
      }
      const conv = await api.createConversation(title);
      await refreshConversations();
      return conv;
    },
    [refreshConversations, useDemo],
  );

  const renameConversation = useCallback(
    async (id: string, title: string) => {
      if (useDemo) {
        setConversations((cs) => cs?.map((c) => (c.id === id ? { ...c, title } : c)) ?? null);
        return;
      }
      await api.updateConversation(id, { title });
      await refreshConversations();
    },
    [refreshConversations, useDemo],
  );

  const setPinned = useCallback(
    async (id: string, pinned: boolean) => {
      if (useDemo) {
        setConversations((cs) => cs?.map((c) => (c.id === id ? { ...c, pinned } : c)) ?? null);
        return;
      }
      await api.updateConversation(id, { pinned });
      await refreshConversations();
    },
    [refreshConversations, useDemo],
  );

  const removeConversation = useCallback(
    async (id: string) => {
      if (useDemo) {
        setConversations((cs) => cs?.filter((c) => c.id !== id) ?? null);
        setMessagesByConv((m) => {
          const next = { ...m };
          delete next[id];
          return next;
        });
        loadedConvs.current.delete(id);
        return;
      }
      await api.deleteConversation(id);
      sockets.current.get(id)?.close();
      sockets.current.delete(id);
      loadedConvs.current.delete(id);
      setMessagesByConv((m) => {
        const next = { ...m };
        delete next[id];
        return next;
      });
      await refreshConversations();
    },
    [refreshConversations, useDemo],
  );

  const refreshRouteDecision = useCallback(async () => {
    try {
      const decision = await api.routeExplain({
        task_type: "chat",
        complexity: "medium",
        needs_tools: true,
      });
      setRouteDecision(decision);
      setRouteError(null);
    } catch (e) {
      setRouteDecision(null);
      setRouteError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    if (!useDemo) void refreshRouteDecision();
  }, [refreshRouteDecision, useDemo]);

  /* cleanup sockets on unmount */
  useEffect(() => {
    const map = sockets.current;
    return () => {
      for (const s of map.values()) s.close();
      map.clear();
    };
  }, []);

  const value = useMemo<ChatApi>(
    () => ({
      conversations,
      convLoading,
      convError,
      refreshConversations,
      createConversation,
      renameConversation,
      setPinned,
      removeConversation,
      messagesFor: (convId) => (convId ? (messagesByConv[convId] ?? []) : []),
      messagesLoadingFor: (convId) => (convId ? Boolean(messagesLoadingByConv[convId]) : false),
      loadMessages,
      stream,
      inspectorTask,
      toolEvents,
      routeDecision,
      routeError,
      refreshRouteDecision,
      send,
      cancel,
      resolveApproval,
    }),
    [
      conversations,
      convLoading,
      convError,
      refreshConversations,
      createConversation,
      renameConversation,
      setPinned,
      removeConversation,
      messagesByConv,
      messagesLoadingByConv,
      loadMessages,
      stream,
      inspectorTask,
      toolEvents,
      routeDecision,
      routeError,
      refreshRouteDecision,
      send,
      cancel,
      resolveApproval,
    ],
  );

  return <ChatContext.Provider value={value}>{children}</ChatContext.Provider>;
}

export function useChat(): ChatApi {
  const ctx = useContext(ChatContext);
  if (!ctx) throw new Error("useChat must be used inside <ChatProvider>");
  return ctx;
}