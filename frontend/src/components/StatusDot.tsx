/**
 * Status dot — the one status primitive. Colors:
 *   ok: healthy | done | ok | idle    teal accent (or green ok)
 *   warn: degraded | pending | blocked | starting   amber
 *   bad: down | failed | error | cancelled-ish | denied | error   red
 *   info: running | streaming  accent, pulsing
 *   muted: unknown | cancelled | neutral
 */
export type DotTone = "ok" | "warn" | "bad" | "info" | "muted";

export function toneForStatus(status: string | null | undefined): DotTone {
  const s = (status ?? "").toLowerCase();
  if (["running", "streaming", "connecting", "active"].includes(s)) return "info";
  if (["healthy", "done", "ok", "complete", "success"].includes(s)) return "ok";
  if (["degraded", "pending", "blocked", "queued", "starting", "warning"].includes(s)) return "warn";
  if (["down", "failed", "error", "denied", "offline"].includes(s)) return "bad";
  return "muted";
}

const TONE_COLORS: Record<DotTone, string> = {
  ok: "text-ok",
  warn: "text-warn",
  bad: "text-bad",
  info: "text-accent",
  muted: "text-faint",
};

export function StatusDot({
  status,
  pulse,
  size = 7,
  className,
  title,
}: {
  status: string | null | undefined;
  pulse?: boolean;
  size?: number;
  className?: string;
  title?: string;
}) {
  const tone = toneForStatus(status);
  return (
    <span
      className={`inline-block rounded-full ${TONE_COLORS[tone]} ${
        (pulse ?? tone === "info") ? "dot-pulse" : ""
      } ${className ?? ""}`}
      style={{
        width: size,
        height: size,
        backgroundColor: "currentColor",
        boxShadow: `0 0 ${size}px currentColor`,
      }}
      title={title ?? status ?? undefined}
      aria-label={status ?? "status"}
    />
  );
}