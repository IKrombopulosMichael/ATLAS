/**
 * Composer — Enter sends (Shift+Enter newline), attach placeholder (metadata
 * only — no upload endpoint in the API contract yet), cancel while streaming,
 * routed-model chip with the router's "why" in a tooltip.
 */
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import clsx from "clsx";
import { Chip, IconButton, Tooltip } from "../components/ui";
import { IconBolt, IconPaperclip, IconSend, IconStop } from "../components/icons";
import { splitModelId } from "../lib/format";

export interface AttachmentMeta {
  name: string;
  type: string;
  size: number;
}

export function Composer({
  onSend,
  onCancel,
  streaming,
  routeModel,
  routeReason,
  routeError,
  compact,
  value,
  onValueChange,
}: {
  onSend: (content: string, attachments: AttachmentMeta[]) => void;
  onCancel: () => void;
  streaming: boolean;
  routeModel: string | null;
  routeReason: string | null;
  routeError: string | null;
  compact: boolean;
  value: string;
  onValueChange: (v: string) => void;
}) {
  const [attachments, setAttachments] = useState<AttachmentMeta[]>([]);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  // auto-grow up to 6 rows
  useEffect(() => {
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 132)}px`;
  }, [value]);

  const submit = () => {
    const content = value.trim();
    if (!content || streaming) return;
    onSend(content, attachments);
    onValueChange("");
    setAttachments([]);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  };

  const model = routeModel ? splitModelId(routeModel) : null;

  return (
    <div
      className={clsx(
        "border-t border-hairline bg-surface px-4",
        compact ? "py-2.5" : "py-3.5",
      )}
    >
      {/* routed model chip */}
      <div className="mb-2 flex items-center gap-2">
        {model ? (
          <Tooltip
            content={
              <span className="flex flex-col gap-1">
                <span className="font-technical text-accent">{routeModel}</span>
                <span className="text-muted">{routeReason ?? "router gave no reason"}</span>
                <span className="text-faint">POST /api/route/explain · task_type=chat</span>
              </span>
            }
          >
            <Chip tone="accent" className="cursor-help">
              <IconBolt size={10} />
              <span className="font-technical">{model.model}</span>
              <span className="text-faint">via {model.provider}</span>
            </Chip>
          </Tooltip>
        ) : (
          <Chip tone="warn" title={routeError ?? undefined}>
            {routeError ? "router unavailable — sending falls back to default" : "routing…"}
          </Chip>
        )}
        <span className="ml-auto font-technical text-[10px] text-faint">
          enter to send · shift+enter for newline
        </span>
      </div>

      {/* attachment chips */}
      {attachments.length > 0 && (
        <div className="mb-2 flex flex-wrap gap-1.5">
          {attachments.map((a) => (
            <Chip
              key={a.name}
              tone="mono"
              title={`${a.type || "file"} · ${a.size} bytes — metadata only`}
            >
              {a.name}
              <button
                className="ml-0.5 text-faint hover:text-ink"
                aria-label={`Remove ${a.name}`}
                onClick={() => setAttachments((xs) => xs.filter((x) => x.name !== a.name))}
              >
                ×
              </button>
            </Chip>
          ))}
        </div>
      )}

      <div className="flex items-end gap-2 rounded-md border border-hairline bg-bg p-1.5 focus-within:border-accent-line">
        <input
          ref={fileRef}
          type="file"
          multiple
          className="hidden"
          onChange={(e) => {
            const files = Array.from(e.target.files ?? []).map((f) => ({
              name: f.name,
              type: f.type,
              size: f.size,
            }));
            setAttachments((xs) => [...xs, ...files]);
            e.target.value = "";
          }}
        />
        <Tooltip content="Placeholder — attaches file metadata ({name, type, size}). The contract defines attachments: [] but no upload endpoint; content is not transmitted.">
          <IconButton
            label="Attach files"
            variant="subtle"
            className="!h-8 !w-8"
            onClick={() => fileRef.current?.click()}
          >
            <IconPaperclip size={15} />
          </IconButton>
        </Tooltip>

        <textarea
          ref={taRef}
          value={value}
          rows={1}
          onChange={(e) => onValueChange(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="Message ATLAS — tools, tasks and memory are available to the route."
          spellCheck={false}
          className="max-h-[132px] min-h-[32px] flex-1 resize-none bg-transparent px-1 py-1.5 text-[13px] leading-relaxed text-ink placeholder:text-faint focus:outline-none"
        />

        {streaming ? (
          <IconButton
            label="Cancel stream"
            variant="danger"
            className="!h-8 !w-8"
            onClick={onCancel}
          >
            <IconStop size={13} />
          </IconButton>
        ) : (
          <IconButton
            label="Send message"
            variant={value.trim() ? "primary" : "ghost"}
            className="!h-8 !w-8"
            disabled={!value.trim()}
            onClick={submit}
          >
            <IconSend size={14} />
          </IconButton>
        )}
      </div>
    </div>
  );
}