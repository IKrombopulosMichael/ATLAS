/**
 * App shell — left rail + (conversation sidebar on chat routes) + main stage
 * + contextual right inspector. Hash routing handled in App.tsx.
 */
import { useEffect, useState, type ReactNode } from "react";
import { useLocation, useParams } from "react-router-dom";
import { LeftRail } from "./LeftRail";
import { ConversationSidebar } from "./ConversationSidebar";
import { RightInspector } from "./RightInspector";
import { Button } from "../components/ui";
import { IconWarn } from "../components/icons";
import { useApp } from "../state/AppProvider";

export function AppShell({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const { conversationId } = useParams();
  const onChat = pathname.startsWith("/chat");
  const { backendUp, healthError, refreshHealth, demoMode } = useApp();
  const [inspectorOpen, setInspectorOpen] = useState(true);

  // Auto-close the inspector on narrow viewports.
  useEffect(() => {
    const mq = window.matchMedia("(max-width: 1180px)");
    const apply = () => setInspectorOpen((o) => (mq.matches ? false : o));
    apply();
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, []);

  return (
    <div className="flex h-full flex-col">
      {/* backend status banner */}
      {!backendUp && (
        <div className="flex items-center gap-2 border-b border-bad/30 bg-bad-soft px-4 py-1.5">
          <IconWarn size={13} className="text-bad" />
          <p className="flex-1 truncate text-[12px] text-bad">
            {healthError ??
              "Cannot reach the ATLAS backend on 127.0.0.1:8000 — panels will show honest empty/error states."}
          </p>
          <Button
            variant="ghost"
            size="sm"
            className="!border-bad/40 !text-bad"
            onClick={() => void refreshHealth()}
          >
            Retry
          </Button>
        </div>
      )}

      <div className="flex flex-1 overflow-hidden">
        <LeftRail
          inspectorOpen={inspectorOpen}
          onToggleInspector={() => setInspectorOpen((o) => !o)}
        />
        {onChat && <ConversationSidebar activeId={conversationId ?? null} />}
        <main className="min-w-0 flex-1 overflow-hidden">{children}</main>
        <RightInspector open={inspectorOpen} onClose={() => setInspectorOpen(false)} />
      </div>

      {demoMode && (
        <div className="border-t border-warn/30 bg-warn-soft px-4 py-1 text-center text-[11px] text-warn">
          DEV MOCK mode — data below is scripted demo content, not live ATLAS output.
        </div>
      )}
    </div>
  );
}