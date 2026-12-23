import type { EngineEvent } from "@/api/types";
import { Pill } from "@/components/ui";
import { pct } from "@/lib/format";

/** Open-tail state: anchored, still at the high, open, or not enough analogs. */
export function OpenTailPill({ event, threshold }: { event: EngineEvent; threshold: number }) {
  if (event.open_tail === null) {
    return (
      <Pill tone="neutral" title="Not enough analog days to measure the open tail">
        Tail —
      </Pill>
    );
  }
  const title =
    `Open tail: ${pct(event.open_tail)} of analog days still rose ≥3 °F / ≥2 °C after this local time. ` +
    `The edge strategy only opens positions when the open tail is ≤ ${pct(threshold)} (anchored day) and the latest ` +
    "report is below the day's high.";
  if (event.anchored) {
    return (
      <Pill tone="ok" title={title}>
        Anchored {pct(event.open_tail, 0)}
      </Pill>
    );
  }
  if (event.open_tail <= threshold && event.high_turned === false) {
    return (
      <Pill tone="warning" title={title}>
        At high
      </Pill>
    );
  }
  return (
    <Pill tone="warning" title={title}>
      Open {pct(event.open_tail, 0)}
    </Pill>
  );
}
