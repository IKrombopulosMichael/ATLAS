/** Left rail — wordmark, section nav, backend health indicator. */
import { NavLink } from "react-router-dom";
import clsx from "clsx";
import {
  AtlasMark,
} from "../components/Logo";
import { StatusDot } from "../components/StatusDot";
import {
  Button,
  Tooltip,
} from "../components/ui";
import {
  IconAgents,
  IconChat,
  IconMemory,
  IconModels,
  IconSettings,
  IconTools,
} from "../components/icons";
import { useApp } from "../state/AppProvider";

const NAV = [
  { to: "/chat", label: "Chat", Icon: IconChat },
  { to: "/models", label: "Models", Icon: IconModels },
  { to: "/agents", label: "Agents", Icon: IconAgents },
  { to: "/memory", label: "Memory", Icon: IconMemory },
  { to: "/tools", label: "Tools", Icon: IconTools },
  { to: "/settings", label: "Settings", Icon: IconSettings },
];

export function LeftRail({
  inspectorOpen,
  onToggleInspector,
}: {
  inspectorOpen: boolean;
  onToggleInspector: () => void;
}) {
  const { health, healthError, checking } = useApp();
  const up = health !== null;

  return (
    <nav
      aria-label="Primary"
      className="flex w-[58px] shrink-0 flex-col items-center gap-1 border-r border-hairline bg-surface py-3"
    >
      <NavLink
        to="/chat"
        title="ATLAS — control room"
        className="mb-3 flex h-10 w-10 items-center justify-center rounded-md text-ink transition-colors hover:bg-white/5"
      >
        <AtlasMark size={24} />
      </NavLink>

      <div className="flex flex-col gap-1">
        {NAV.map(({ to, label, Icon }) => (
          <NavLink
            key={to}
            to={to}
            title={label}
            className={({ isActive }) =>
              clsx(
                "relative flex h-10 w-10 items-center justify-center rounded-md transition-colors",
                isActive
                  ? "bg-accent-soft text-accent"
                  : "text-faint hover:bg-white/5 hover:text-muted",
              )
            }
          >
            {({ isActive }) => (
              <>
                {isActive && (
                  <span className="absolute left-0 top-1/2 h-5 w-[2px] -translate-y-1/2 rounded-full bg-accent" />
                )}
                <Icon size={18} />
                <span className="sr-only">{label}</span>
              </>
            )}
          </NavLink>
        ))}
      </div>

      <div className="flex-1" />

      <Tooltip
        side="bottom"
        content={
          checking ? (
            "Probing backend…"
          ) : up && health ? (
            <span className="font-technical">
              backend ok · v{health.version} · {health.models_count} models
            </span>
          ) : (
            <span className="text-bad">{healthError ?? "backend unreachable"}</span>
          )
        }
      >
        <span className="mb-1 flex h-8 w-8 items-center justify-center">
          <StatusDot status={checking ? "connecting" : up ? "healthy" : "down"} size={8} />
        </span>
      </Tooltip>

      <Button
        variant={inspectorOpen ? "primary" : "ghost"}
        className="mb-3 !h-8 !w-8 !px-0"
        title="Toggle inspector panel"
        onClick={onToggleInspector}
      >
        <span aria-hidden className="text-xs font-technical">
          ▸
        </span>
      </Button>
    </nav>
  );
}