/** One message row — user (right) vs ATLAS (left, with model chip footer). */
import { useState } from "react";
import clsx from "clsx";
import { fmtLatency, fmtTime, fmtTokens } from "../lib/format";
import { StatusDot } from "../components/StatusDot";
import { Chip } from "../components/ui";
import { ToolCallCard } from "./ToolCallCard";
import type { StoredMessage, ToolCallRecord } from "../lib/types";

function ReasoningBlock({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="mb-2 overflow-hidden rounded-md border border-hairline bg-bg">
      <button
        className="flex w-full items-center gap-2 px-2.5 py-1 text-left text-[11px] text-faint hover:text-muted"
        onClick={() => setOpen((o) => !o)}
      >
        <span className={clsx("transition-transform", open && "rotate-90")}>▸</span>
        reasoning
        <span className="font-technical text-[10px]">({text.length} ch)</span>
      </button>
      {open && (
        <pre className="max-h-72 overflow-auto border-t border-hairline px-2.5 py-2 font-technical text-[11px] leading-relaxed whitespace-pre-wrap text-faint">
          {text}
        </pre>
      )}
    </div>
  );
}

export function MessageRow({ msg }: { msg: StoredMessage }) {
  const isUser = msg.role === "user";
  const toolCalls: ToolCallRecord[] = Array.isArray(msg.tool_calls) ? msg.tool_calls : [];
  const time = msg.created_at ? fmtTime(msg.created_at) : null;

  if (isUser) {
    return (
      <article className="flex justify-end">
        <div className="max-w-[78%] rounded-md border border-hairline bg-raised px-3 py-2 elevated">
          <p className="mb-1 text-[10px] uppercase tracking-[0.16em] text-faint">you</p>
          <p className="text-[13px] leading-relaxed whitespace-pre-wrap text-ink">{msg.content}</p>
          {time && <p className="mt-1 font-technical text-[10px] text-faint">{time}</p>}
        </div>
      </article>
    );
  }

  const failed = msg.status === "error";
  const cancelled = msg.status === "cancelled";

  return (
    <article className="flex gap-2.5">
      <span className="mt-1 w-1 shrink-0 self-stretch rounded-full bg-accent-line" />
      <div
        className={clsx(
          "min-w-0 flex-1 rounded-md border bg-surface px-3 py-2.5",
          failed ? "border-bad/40" : cancelled ? "border-hairline" : "border-hairline",
        )}
      >
        <div className="mb-1.5 flex items-center gap-2">
          <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-accent">
            atlas
          </span>
          {failed && <StatusDot status="error" />}
          {cancelled && <Chip tone="warn">cancelled</Chip>}
          {failed && msg.error && (
            <span className="truncate text-[11px] text-bad">{msg.error}</span>
          )}
        </div>

        {msg.reasoning && <ReasoningBlock text={msg.reasoning} />}

        {msg.content ? (
          <p className="text-[13px] leading-relaxed whitespace-pre-wrap text-ink">{msg.content}</p>
        ) : failed ? null : (
          <p className="text-[13px] italic text-faint">(no content — tool-only turn)</p>
        )}

        {toolCalls.length > 0 && (
          <div className="mt-2 space-y-1.5">
            {toolCalls.map((tc, i) => (
              <ToolCallCard
                key={tc.id ?? i}
                name={tc.name}
                args={tc.arguments ?? {}}
                status="ok"
              />
            ))}
          </div>
        )}

        {/* model chip footer */}
        {msg.model && (
          <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-hairline pt-1.5">
            <Chip tone="accent">
              <span className="font-technical">{msg.model}</span>
            </Chip>
            {msg.latency_ms != null && (
              <Chip tone="mono">{fmtLatency(msg.latency_ms)}</Chip>
            )}
            {(msg.tokens_in != null || msg.tokens_out != null) && (
              <Chip tone="mono">
                {fmtTokens(msg.tokens_in ?? 0)} in · {fmtTokens(msg.tokens_out ?? 0)} out
              </Chip>
            )}
            {time && <span className="font-technical ml-auto text-[10px] text-faint">{time}</span>}
          </div>
        )}
      </div>
    </article>
  );
}