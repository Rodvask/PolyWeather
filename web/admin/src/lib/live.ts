import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import type { QueryClient } from "@tanstack/react-query";

/** Every mounted query refetches this often while the tab is visible. */
export const LIVE_REFETCH_MS = 30_000;
/** Data older than this is flagged in the header. */
export const STALE_AFTER_MS = 180_000;

/**
 * Make every query refetch on the live interval. Only queries with a mounted
 * observer poll, so this covers exactly the visible page; react-query pauses
 * the interval while the tab is hidden (`refetchIntervalInBackground: false`)
 * and refetches on focus.
 */
export function enableLiveRefetch(client: QueryClient): void {
  const defaults = client.getDefaultOptions();
  if (defaults.queries?.refetchInterval === LIVE_REFETCH_MS) return;
  client.setDefaultOptions({
    ...defaults,
    queries: { ...defaults.queries, refetchInterval: LIVE_REFETCH_MS, refetchIntervalInBackground: false },
  });
}

/**
 * Oldest `dataUpdatedAt` among the active page queries, or 0 before any data.
 * Session (`me`) and build (`meta`) queries are not page data and are skipped.
 */
export function useDataUpdatedAt(client: QueryClient): number {
  const cache = client.getQueryCache();
  const subscribe = useCallback((listener: () => void) => cache.subscribe(listener), [cache]);
  return useSyncExternalStore(subscribe, () => {
    let oldest = 0;
    for (const query of cache.getAll()) {
      const key = query.queryKey[0];
      if (key === "me" || key === "meta" || !query.isActive()) continue;
      const at = query.state.dataUpdatedAt;
      if (at && (!oldest || at < oldest)) oldest = at;
    }
    return oldest;
  });
}

/** `Date.now()`, re-rendered every `intervalMs`. */
export function useNow(intervalMs = 1000): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), intervalMs);
    return () => window.clearInterval(timer);
  }, [intervalMs]);
  return now;
}

/** Compact elapsed time for a ticking label: `8s`, `2m 05s`, `14m`, `3h 12m`. */
export function elapsed(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 10) return `${minutes}m ${String(seconds % 60).padStart(2, "0")}s`;
  if (minutes < 60) return `${minutes}m`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}
