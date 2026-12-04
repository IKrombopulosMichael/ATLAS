/** Collapsible tool-call card — args JSON (mono), result summary, status. */
import { useState } from "react";
import clsx from "clsx";
import { prettyJson, truncate } from "../lib/format";
import { StatusDot } from "../components/StatusDot";
import { Chip } from "../components/ui";
import { IconChevron } from "../components/icons";
import type { ToolActivityStatus } from "../lib/types";

const PERMISSION_TONE: Record<string, "mono" | "ok" | "warn" | "bad"> = {
  auto: "ok",
  workspace: "mono",
  sensitive: "warn",
  denied: "bad",
};

export function ToolCallCard({
  name,
  args,
  permission,
  status,
  summary,
  defaultOpen = false,
}: {
  name: string;
  args: Record<string, unknown>;
  permission?: string;
  status: ToolActivityStatus;
  summary?: string;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen || status === "error");
  return (
    <div className="overflow-hidden rounded-md border border-hairline bg-bg">
      <button
        className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left transition-colors hover:bg-white/[0.03]"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
      >
        <IconChevron
          size={12}
          className={clsx("shrink-0 text-faint transition-transform", open && "rotate-180")}
        />
        <StatusDot
          status={status === "running" ? "running" : status === "ok" ? "ok" : "error"}
        />
        <span className="font-technical shrink-0 text-[12px] text-ink">{name}</span>
        {permission && (
          <Chip tone={PERMISSION_TONE[permission] ?? "mono"}>{permission}</Chip>
        )}
        <span className="flex-1 truncate text-right text-[11px] text-faint">
          {status === "running"
            ? "running…"
            : summary
              ? truncate(summary.replace(/\s+/g, " "), 80)
              : status === "error"
                ? "failed"
                : "done"}
        </span>
      </button>
      {open && (
        <div className="space-y-2 border-t border-hairline px-2.5 py-2">
          <div>
            <p className="mb-1 text-[10px] uppercase tracking-wide text-faint">arguments</p>
            <pre className="max-h-64 overflow-auto rounded-xs border border-hairline bg-surface p-2 font-technical text-[11px] leading-relaxed text-muted">
              {prettyJson(args) || "{}"}
            </pre>
          </div>
          {summary != null && (
            <div>
              <p className="mb-1 text-[10px] uppercase tracking-wide text-faint">result</p>
              <p
                className={clsx(
                  "text-[12px] leading-relaxed",
                  status === "error" ? "text-bad" : "text-muted",
                )}
              >
                {summary}
              </p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}