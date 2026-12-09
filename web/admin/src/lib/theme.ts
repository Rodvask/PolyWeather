import { useCallback, useSyncExternalStore } from "react";

export type Theme = "light" | "dark";

// index.html applies the same key before first paint; keep both in sync.
const STORAGE_KEY = "polyweather:theme";
const THEME_COLOR: Record<Theme, string> = { dark: "#0a0d12", light: "#f5f8fc" };
const lightQuery = window.matchMedia("(prefers-color-scheme: light)");
const listeners = new Set<() => void>();

function storedTheme(): Theme | null {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null;
  }
}

function systemTheme(): Theme {
  return lightQuery.matches ? "light" : "dark";
}

/** The stored choice, or the OS preference when the user never picked one. */
function currentTheme(): Theme {
  return storedTheme() ?? systemTheme();
}

function apply(): void {
  const theme = currentTheme();
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", THEME_COLOR[theme]);
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  if (!listeners.size) {
    lightQuery.addEventListener("change", apply);
    window.addEventListener("storage", apply);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (!listeners.size) {
      lightQuery.removeEventListener("change", apply);
      window.removeEventListener("storage", apply);
    }
  };
}

/**
 * Current theme and a toggle. Toggling back to the OS preference clears the
 * stored choice, so the dashboard follows the system again.
 */
export function useTheme(): [Theme, () => void] {
  const theme = useSyncExternalStore(subscribe, currentTheme);
  const toggle = useCallback(() => {
    const next: Theme = currentTheme() === "dark" ? "light" : "dark";
    try {
      if (next === systemTheme()) localStorage.removeItem(STORAGE_KEY);
      else localStorage.setItem(STORAGE_KEY, next);
    } catch {
      document.documentElement.dataset.theme = next;
      return;
    }
    apply();
  }, []);
  return [theme, toggle];
}
