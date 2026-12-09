import { useCallback } from "react";
import { useSearchParams } from "react-router-dom";
import type { Mode } from "@/api/types";

/** The trading mode lives in the `mode` query param; anything but `live` is paper. */
export function parseMode(value: string | null): Mode {
  return value === "live" ? "live" : "paper";
}

export function useMode(): Mode {
  const [params] = useSearchParams();
  return parseMode(params.get("mode"));
}

/** Search string that carries the mode across navigation (paper is the default). */
export function modeSearch(mode: Mode): string {
  return mode === "live" ? "?mode=live" : "";
}

export function useSetMode(): (mode: Mode) => void {
  const [, setParams] = useSearchParams();
  return useCallback(
    (mode: Mode) =>
      setParams((current) => {
        const next = new URLSearchParams(current);
        if (mode === "live") next.set("mode", "live");
        else next.delete("mode");
        return next;
      }),
    [setParams],
  );
}

export const MODE_LABEL: Record<Mode, string> = { paper: "Paper", live: "Live" };
