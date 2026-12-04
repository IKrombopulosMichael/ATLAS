/**
 * Data-loading hook for panels: loading state, honest error state, and a
 * user-initiated dev-mock fallback for when the backend is unreachable.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useApp } from "../state/AppProvider";

export interface Resource<T> {
  data: T | null;
  loading: boolean;
  error: unknown;
  /** True when the data currently shown came from the dev-mock module. */
  isDemo: boolean;
  reload: () => void;
  loadDemo: () => void;
  hasDemo: boolean;
}

export function useResource<T>(
  fetcher: () => Promise<T>,
  opts: { demo?: () => T; deps?: unknown[]; pollMs?: number },
): Resource<T> {
  const { deps = [], demo, pollMs } = opts;
  const { demoMode, backendUp, enableDemo } = useApp();
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [demoLoaded, setDemoLoaded] = useState(false);
  const [nonce, setNonce] = useState(0);

  const key = useMemo(() => JSON.stringify(deps), [deps]);
  const useDemoData = demoMode && !backendUp && demo != null;

  useEffect(() => {
    let cancelled = false;
    if (useDemoData && demo) {
      setData(demo());
      setError(null);
      setLoading(false);
      setDemoLoaded(true);
      return;
    }
    setLoading(true);
    fetcher()
      .then((d) => {
        if (cancelled) return;
        setData(d);
        setError(null);
      })
      .catch((e) => {
        if (cancelled) return;
        setError(e);
        setData(null);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, nonce, useDemoData]);

  useEffect(() => {
    if (!pollMs || useDemoData) return;
    const t = window.setInterval(() => setNonce((n) => n + 1), pollMs);
    return () => window.clearInterval(t);
  }, [pollMs, useDemoData]);

  const loadDemo = useCallback(() => {
    if (demo) {
      setData(demo());
      setError(null);
      setDemoLoaded(true);
      enableDemo();
    }
  }, [demo, enableDemo]);

  return {
    data,
    loading,
    error,
    isDemo: demoLoaded,
    reload: () => setNonce((n) => n + 1),
    loadDemo,
    hasDemo: demo != null,
  };
}