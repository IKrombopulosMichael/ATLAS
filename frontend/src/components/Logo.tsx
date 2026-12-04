/**
 * ATLAS wordmark — geometric angular 'A' mark + wordmark, inline SVG.
 * Mark: two structural legs + a crossbar cut (the "control slit"), echoing
 * the control-room grid. Purely decorative; text is conveyed by adjacent DOM
 * labels for accessibility.
 */

export function AtlasMark({ size = 26, className }: { size?: number; className?: string }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      className={className}
      aria-hidden="true"
    >
      {/* outer A */}
      <path
        d="M16 3.5 29 28.5h-5.6L16 14.2 8.6 28.5H3L16 3.5Z"
        fill="currentColor"
      />
      {/* crossbar, negative-cut look */}
      <path d="M10.6 21.4h10.8L16 12.6l-5.4 8.8Z" fill="var(--color-bg)" />
      {/* accent slit on the right leg */}
      <path d="M22.6 28.5 16 16.9l1.7-2.8 6.4 14.4h-1.5Z" fill="var(--color-accent)" opacity="0.9" />
    </svg>
  );
}

export function AtlasWordmark({
  size = 26,
  className,
  showWordmark = true,
}: {
  size?: number;
  className?: string;
  showWordmark?: boolean;
}) {
  return (
    <span className={`flex items-center gap-2.5 ${className ?? ""}`}>
      <AtlasMark size={size} className="shrink-0 text-ink" />
      {showWordmark && (
        <span className="flex flex-col leading-none">
          <span
            className="font-technical font-bold text-ink"
            style={{ fontSize: size * 0.56, letterSpacing: "0.22em", fontWeight: 700 }}
          >
            ATLAS
          </span>
          <span
            className="text-faint uppercase"
            style={{ fontSize: Math.max(7, size * 0.28), letterSpacing: "0.32em" }}
          >
            control room
          </span>
        </span>
      )}
    </span>
  );
}