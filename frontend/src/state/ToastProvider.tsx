/** Toast system — error/info/success notices, bottom-right, auto-dismiss. */
import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import clsx from "clsx";
import { IconCheck, IconClose, IconInfo, IconWarn } from "../components/icons";

export type ToastKind = "ok" | "warn" | "bad" | "info";

export interface Toast {
  id: number;
  kind: ToastKind;
  title: string;
  message?: string;
}

interface ToastApi {
  toasts: Toast[];
  push: (kind: ToastKind, title: string, message?: string, ttlMs?: number) => void;
  dismiss: (id: number) => void;
}

const ToastContext = createContext<ToastApi | null>(null);

const KIND_STYLE: Record<ToastKind, { border: string; icon: ReactNode }> = {
  ok: { border: "border-ok/40", icon: <IconCheck size={13} className="text-ok" /> },
  warn: { border: "border-warn/40", icon: <IconWarn size={13} className="text-warn" /> },
  bad: { border: "border-bad/40", icon: <IconWarn size={13} className="text-bad" /> },
  info: { border: "border-info/40", icon: <IconInfo size={13} className="text-info" /> },
};

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextId = useRef(1);

  const dismiss = useCallback((id: number) => {
    setToasts((t) => t.filter((x) => x.id !== id));
  }, []);

  const push = useCallback(
    (kind: ToastKind, title: string, message?: string, ttlMs = kind === "bad" ? 8000 : 4500) => {
      const id = nextId.current++;
      setToasts((t) => [...t.slice(-4), { id, kind, title, message }]);
      window.setTimeout(() => dismiss(id), ttlMs);
    },
    [dismiss],
  );

  const api = useMemo(() => ({ toasts, push, dismiss }), [toasts, push, dismiss]);

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="pointer-events-none fixed bottom-4 right-4 z-[200] flex w-[340px] flex-col gap-2">
        {toasts.map((t) => (
          <div
            key={t.id}
            role="status"
            className={clsx(
              "toast-in pointer-events-auto flex items-start gap-2.5 rounded-md border bg-overlay/95 px-3 py-2.5 elevated backdrop-blur",
              KIND_STYLE[t.kind].border,
            )}
          >
            <span className="mt-[2px] shrink-0">{KIND_STYLE[t.kind].icon}</span>
            <div className="min-w-0 flex-1">
              <p className="text-[13px] font-medium text-ink">{t.title}</p>
              {t.message && (
                <p className="mt-0.5 text-xs leading-relaxed text-muted break-words">{t.message}</p>
              )}
            </div>
            <button
              aria-label="Dismiss"
              className="shrink-0 rounded-xs p-0.5 text-faint hover:text-ink"
              onClick={() => dismiss(t.id)}
            >
              <IconClose size={12} />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast must be used inside <ToastProvider>");
  return ctx;
}