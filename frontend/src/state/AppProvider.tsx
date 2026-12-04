/**
 * App-level state: backend health probe, demo-mode switch.
 * Demo mode ONLY activates when the user explicitly opts in from an
 * "unreachable" error state — never silently.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { api, pingBackend } from "../lib/api";
import type { Health } from "../lib/types";

interface AppApi {
  health: Health | null;
  healthError: string | null;
  checking: boolean;
  refreshHealth: () => Promise<void>;
  /** True after a successful probe. */
  backendUp: boolean;
  demoMode: boolean;
  enableDemo: () => void;
  disableDemo: () => void;
}

const AppContext = createContext<AppApi | null>(null);

export function AppProvider({ children }: { children: ReactNode }) {
  const [health, setHealth] = useState<Health | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [checking, setChecking] = useState(true);
  const [demoMode, setDemoMode] = useState(false);

  const refreshHealth = useCallback(async () => {
    setChecking(true);
    const up = await pingBackend();
    setChecking(false);
    if (up) {
      try {
        setHealth(await api.health());
        setHealthError(null);
      } catch (e) {
        setHealth(null);
        setHealthError((e as Error).message);
      }
    } else {
      setHealth(null);
      setHealthError("Backend not reachable on /api — is uvicorn running on 127.0.0.1:8000?");
    }
  }, []);

  useEffect(() => {
    void refreshHealth();
    const t = window.setInterval(() => void refreshHealth(), 30_000);
    return () => window.clearInterval(t);
  }, [refreshHealth]);

  const apiValue = useMemo<AppApi>(
    () => ({
      health,
      healthError,
      checking,
      refreshHealth,
      backendUp: health !== null,
      demoMode,
      enableDemo: () => setDemoMode(true),
      disableDemo: () => setDemoMode(false),
    }),
    [health, healthError, checking, refreshHealth, demoMode],
  );

  return <AppContext.Provider value={apiValue}>{children}</AppContext.Provider>;
}

export function useApp(): AppApi {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error("useApp must be used inside <AppProvider>");
  return ctx;
}