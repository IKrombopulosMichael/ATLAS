/** Persistent DEV MOCK ribbon — shown on any panel rendering dev-mock data. */
import { useApp } from "../state/AppProvider";

export function DemoRibbon({ what }: { what: string }) {
  const { disableDemo, demoMode, refreshHealth } = useApp();
  if (!demoMode) return null;
  return (
    <div className="flex items-center gap-2 border-b border-warn/30 bg-warn-soft px-4 py-1.5">
      <span className="rounded-xs border border-warn/40 px-1.5 py-px text-[10px] font-bold uppercase tracking-[0.14em] text-warn">
        dev mock
      </span>
      <p className="flex-1 truncate text-[11px] text-warn/90">
        {what} — ATLAS backend unreachable. Demo data is scripted, not real product output.
      </p>
      <button
        className="text-[11px] text-warn underline hover:no-underline"
        onClick={() => {
          disableDemo();
          void refreshHealth();
        }}
      >
        re-check backend
      </button>
    </div>
  );
}