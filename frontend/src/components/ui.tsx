/** ATLAS UI primitives — no stock component library. */
import clsx from "clsx";
import {
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
  useEffect,
} from "react";
import { IconClose, IconRefresh } from "./icons";
import { ApiError } from "../lib/types";

export const cn = clsx;

/* --------------------------------------------------------------- buttons */

type Variant = "primary" | "ghost" | "danger" | "subtle";

const VARIANTS: Record<Variant, string> = {
  primary:
    "bg-accent-soft text-accent-strong border border-accent-line hover:bg-accent/20 hover:border-accent/60",
  ghost: "border border-hairline text-muted hover:text-ink hover:border-hairline-strong bg-transparent",
  danger: "border border-bad/40 text-bad bg-bad-soft hover:bg-bad/20",
  subtle: "text-muted hover:text-ink hover:bg-white/5 border border-transparent",
};

export function Button({
  variant = "ghost",
  size = "md",
  className,
  children,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: "sm" | "md" }) {
  return (
    <button
      className={cn(
        "inline-flex items-center justify-center gap-1.5 rounded-xs font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed select-none",
        size === "sm" ? "h-7 px-2 text-xs" : "h-8 px-3 text-[13px]",
        VARIANTS[variant],
        className,
      )}
      {...rest}
    >
      {children}
    </button>
  );
}

export function IconButton({
  label,
  variant = "ghost",
  className,
  children,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { label: string; variant?: Variant }) {
  return (
    <button
      aria-label={label}
      title={label}
      className={cn(
        "inline-flex h-7 w-7 items-center justify-center rounded-xs transition-colors disabled:opacity-40",
        VARIANTS[variant],
        className,
      )}
      {...rest}
    >
      {children}
    </button>
  );
}

/* ----------------------------------------------------------------- chips */

export type ChipTone = "default" | "accent" | "ok" | "warn" | "bad" | "info" | "mono";

const CHIP_TONES: Record<ChipTone, string> = {
  default: "border-hairline text-muted bg-white/[0.03]",
  accent: "border-accent-line text-accent-strong bg-accent-soft",
  ok: "border-ok/30 text-ok bg-ok-soft",
  warn: "border-warn/30 text-warn bg-warn-soft",
  bad: "border-bad/30 text-bad bg-bad-soft",
  info: "border-info/30 text-info bg-info-soft",
  mono: "border-hairline text-muted bg-white/[0.03] font-technical",
};

export function Chip({
  tone = "default",
  className,
  children,
  title,
}: {
  tone?: ChipTone;
  className?: string;
  children: ReactNode;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex items-center gap-1 rounded-xs border px-1.5 py-px text-[11px] leading-4 whitespace-nowrap",
        CHIP_TONES[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

/* ----------------------------------------------------------------- cards */

export function Card({
  className,
  children,
  onClick,
}: {
  className?: string;
  children: ReactNode;
  onClick?: () => void;
}) {
  return (
    <div
      onClick={onClick}
      className={cn("rounded-md border border-hairline bg-surface elevated", className)}
    >
      {children}
    </div>
  );
}

export function SectionHeader({
  title,
  hint,
  actions,
  className,
}: {
  title: string;
  hint?: string;
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("flex items-center justify-between gap-3", className)}>
      <div className="min-w-0">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.18em] text-faint">
          {title}
        </h2>
        {hint && <p className="mt-0.5 text-xs text-muted">{hint}</p>}
      </div>
      {actions && <div className="flex shrink-0 items-center gap-1.5">{actions}</div>}
    </div>
  );
}

/* ------------------------------------------------------------------ misc */

export function Spinner({ size = 13 }: { size?: number }) {
  return (
    <span
      role="status"
      className="inline-block animate-spin rounded-full border-current border-t-transparent align-[-2px]"
      style={{ width: size, height: size, borderWidth: 1.5 }}
    />
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("skeleton h-3", className)} />;
}

export function EmptyState({
  title,
  hint,
  action,
  className,
}: {
  title: string;
  hint?: string;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center rounded-md border border-dashed border-hairline px-6 py-10 text-center",
        className,
      )}
    >
      <p className="text-sm font-medium text-muted">{title}</p>
      {hint && <p className="mt-1 max-w-sm text-xs leading-relaxed text-faint">{hint}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

/** Honest failure state — details from ApiError, never a fake placeholder. */
export function ErrorState({
  error,
  onRetry,
  retryLabel = "Retry",
  title = "Request failed",
  action,
  className,
}: {
  error: unknown;
  onRetry?: () => void;
  retryLabel?: string;
  title?: string;
  action?: ReactNode;
  className?: string;
}) {
  const apiErr = error instanceof ApiError ? error : null;
  const unreachable = apiErr != null && apiErr.status === 0;
  const detail = apiErr ? apiErr.detail : String((error as Error)?.message ?? error);
  return (
    <div
      role="alert"
      className={cn(
        "flex flex-col gap-2 rounded-md border border-bad/30 bg-bad-soft/50 px-4 py-3",
        className,
      )}
    >
      <p className="text-[13px] font-medium text-bad">
        {unreachable ? "ATLAS backend unreachable" : title}
        {apiErr != null && apiErr.status > 0 && (
          <span className="ml-2 font-technical text-faint">HTTP {apiErr.status}</span>
        )}
      </p>
      <p className="text-xs leading-relaxed text-muted break-words">{detail}</p>
      <div className="flex items-center gap-2">
        {onRetry && (
          <Button variant="ghost" size="sm" onClick={onRetry}>
            <IconRefresh size={12} />
            {retryLabel}
          </Button>
        )}
        {action}
      </div>
    </div>
  );
}

/* --------------------------------------------------------------- tooltip */

export function Tooltip({
  content,
  children,
  side = "top",
  className,
}: {
  content: ReactNode;
  children: ReactNode;
  side?: "top" | "bottom";
  className?: string;
}) {
  return (
    <span className={cn("group/tt relative inline-flex", className)}>
      {children}
      <span
        role="tooltip"
        className={clsx(
          "pointer-events-none absolute left-1/2 z-50 hidden w-max max-w-[280px] -translate-x-1/2 rounded-xs border border-hairline-strong bg-overlay px-2.5 py-1.5 text-[11px] leading-relaxed text-ink shadow-lg group-hover/tt:block",
          side === "top" ? "bottom-full mb-1.5" : "top-full mt-1.5",
        )}
      >
        {content}
      </span>
    </span>
  );
}

/* ----------------------------------------------------------------- modal */

export function Modal({
  open,
  onClose,
  title,
  subtitle,
  children,
  footer,
  width = 480,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle?: string;
  children: ReactNode;
  footer?: ReactNode;
  width?: number;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;
  return (
    <div
      className="fade-in fixed inset-0 z-[100] flex items-center justify-center bg-black/60 p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        style={{ width }}
        className="modal-in max-h-[85vh] overflow-auto rounded-md border border-hairline-strong bg-surface elevated"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-4 border-b border-hairline px-4 py-3">
          <div>
            <h3 className="text-sm font-semibold text-ink">{title}</h3>
            {subtitle && <p className="mt-0.5 text-xs text-muted">{subtitle}</p>}
          </div>
          <IconButton label="Close" variant="subtle" onClick={onClose}>
            <IconClose size={14} />
          </IconButton>
        </div>
        <div className="px-4 py-4">{children}</div>
        {footer && (
          <div className="flex items-center justify-end gap-2 border-t border-hairline px-4 py-3">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------- forms */

export function Field({
  label,
  hint,
  children,
  className,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <label className={cn("block", className)}>
      <span className="mb-1 block text-[11px] font-semibold uppercase tracking-[0.14em] text-faint">
        {label}
      </span>
      {children}
      {hint && <span className="mt-1 block text-[11px] text-faint">{hint}</span>}
    </label>
  );
}

const INPUT_CLS =
  "w-full rounded-xs border border-hairline bg-bg px-2.5 py-1.5 text-[13px] text-ink placeholder:text-faint transition-colors focus:border-accent-line focus:outline-none";

export function TextInput({
  className,
  ...rest
}: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={cn(INPUT_CLS, className)} {...rest} />;
}

export function TextArea({
  className,
  ...rest
}: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return (
    <textarea
      className={cn(INPUT_CLS, "resize-y leading-relaxed", className)}
      {...rest}
    />
  );
}

export function Select({
  className,
  children,
  ...rest
}: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select className={cn(INPUT_CLS, "cursor-pointer pr-7", className)} {...rest}>
      {children}
    </select>
  );
}

/** Technical/monospace data readout: label left, mono value right. */
export function KVRow({
  k,
  v,
  tone,
}: {
  k: string;
  v: ReactNode;
  tone?: "default" | "ok" | "warn" | "bad";
}) {
  const color =
    tone === "ok" ? "text-ok" : tone === "warn" ? "text-warn" : tone === "bad" ? "text-bad" : "text-ink";
  return (
    <div className="flex items-baseline justify-between gap-3 py-[3px]">
      <span className="shrink-0 text-[11px] uppercase tracking-wide text-faint">{k}</span>
      <span className={cn("font-technical truncate text-right", color)}>{v}</span>
    </div>
  );
}