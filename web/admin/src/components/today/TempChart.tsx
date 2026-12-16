import { useLayoutEffect, useMemo, useRef, useState, type PointerEvent, type RefObject } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { EventObservations } from "@/api/types";
import { temp } from "@/lib/format";

const DAY = 24 * 60;
const HEIGHT = 120;
const PAD = { top: 8, right: 10, bottom: 18, left: 30 };
const HOURS = [0, 6, 12, 18, 24];

function clockLabel(minute: number): string {
  return `${String(Math.floor(minute / 60) % 24).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")}`;
}

function useWidth(): [RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    setWidth(node.clientWidth);
    const observer = new ResizeObserver((entries) => {
      const next = Math.round(entries[0]?.contentRect.width ?? 0);
      setWidth((current) => (current === next ? current : next));
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

/** Today's routine temperatures, running max, outlook band and bracket edges. */
export function TempChart({ data }: { data: EventObservations }) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  const { points, outlook, bounds, unit } = data;

  const layout = useMemo(() => {
    const values = points.map((point) => point.value);
    if (outlook) values.push(outlook.p10, outlook.p90);
    if (data.max_so_far !== null) values.push(data.max_so_far);
    if (!values.length) return null;
    let low = Math.min(...values) - 1;
    let high = Math.max(...values) + 1;
    const minSpan = unit === "F" ? 8 : 4;
    if (high - low < minSpan) {
      const mid = (high + low) / 2;
      low = mid - minSpan / 2;
      high = mid + minSpan / 2;
    }
    const step = Math.max(1, Math.ceil((high - low) / 5));
    const ticks: number[] = [];
    for (let value = Math.ceil(low / step) * step; value <= high; value += step) ticks.push(value);
    return { low, high, ticks };
  }, [points, outlook, data.max_so_far, unit]);

  const innerW = Math.max(0, width - PAD.left - PAD.right);
  const innerH = HEIGHT - PAD.top - PAD.bottom;
  const x = (minute: number) => PAD.left + (minute / DAY) * innerW;
  const y = (value: number) =>
    layout ? PAD.top + ((layout.high - value) / (layout.high - layout.low)) * innerH : PAD.top;

  if (!layout) {
    return (
      <div className="temp-chart" ref={ref}>
        <div className="temp-chart-empty muted">No routine reports for this local day yet.</div>
      </div>
    );
  }

  // Running max as a step line: it only moves up at each new high.
  let running = -Infinity;
  const maxSegments: string[] = [];
  for (const point of points) {
    if (point.value <= running) continue;
    const from = running === -Infinity ? point.value : running;
    maxSegments.push(`${maxSegments.length ? "L" : "M"}${x(point.minute)},${y(from)}`);
    running = point.value;
    maxSegments.push(`L${x(point.minute)},${y(running)}`);
  }
  if (points.length) {
    const last = points[points.length - 1].minute;
    maxSegments.push(`L${x(Math.max(last, data.now_minute ?? last))},${y(running)}`);
  }
  const maxPath = maxSegments.join("");

  const tempPath = points.map((point, index) => `${index ? "L" : "M"}${x(point.minute)},${y(point.value)}`).join("");
  const lastMinute = points.length ? points[points.length - 1].minute : 0;
  const bandStart = Math.min(DAY, Math.max(lastMinute, data.now_minute ?? lastMinute));
  const visibleBounds = bounds.filter((bound) => bound > layout.low && bound < layout.high);
  const hovered = hover !== null ? points[hover] : null;

  const onMove = (event: PointerEvent<SVGSVGElement>) => {
    if (!points.length || innerW <= 0) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const minute = ((event.clientX - rect.left - PAD.left) / innerW) * DAY;
    let best = 0;
    for (let index = 1; index < points.length; index += 1) {
      if (Math.abs(points[index].minute - minute) < Math.abs(points[best].minute - minute)) best = index;
    }
    setHover(best);
  };

  return (
    <div className="temp-chart" ref={ref}>
      {width > 0 ? (
        <svg
          width={width}
          height={HEIGHT}
          role="img"
          aria-label={`Routine temperatures for ${data.city}`}
          onPointerMove={onMove}
          onPointerLeave={() => setHover(null)}
        >
          {visibleBounds.map((bound) => (
            <line key={`b${bound}`} className="tc-bound" x1={PAD.left} x2={PAD.left + innerW} y1={y(bound)} y2={y(bound)} />
          ))}
          {layout.ticks.map((tick) => (
            <text key={`t${tick}`} className="tc-axis" x={PAD.left - 5} y={y(tick)} dy="0.32em" textAnchor="end">
              {tick}°
            </text>
          ))}
          {HOURS.map((hour) => (
            <g key={`h${hour}`}>
              <line className="tc-hour" x1={x(hour * 60)} x2={x(hour * 60)} y1={PAD.top} y2={PAD.top + innerH} />
              <text
                className="tc-axis"
                x={x(hour * 60)}
                y={HEIGHT - 5}
                textAnchor={hour === 0 ? "start" : hour === 24 ? "end" : "middle"}
              >
                {String(hour).padStart(2, "0")}h
              </text>
            </g>
          ))}
          {outlook && bandStart < DAY ? (
            <g>
              <rect
                className="tc-band"
                x={x(bandStart)}
                y={y(outlook.p90 + 0.5)}
                width={x(DAY) - x(bandStart)}
                height={Math.max(1, y(outlook.p10 - 0.5) - y(outlook.p90 + 0.5))}
              />
              <line className="tc-p50" x1={x(bandStart)} x2={x(DAY)} y1={y(outlook.p50)} y2={y(outlook.p50)} />
            </g>
          ) : null}
          {data.now_minute !== null && data.now_minute > 0 && data.now_minute < DAY ? (
            <line className="tc-now" x1={x(data.now_minute)} x2={x(data.now_minute)} y1={PAD.top} y2={PAD.top + innerH} />
          ) : null}
          <path className="tc-max" d={maxPath} />
          <path className="tc-temp" d={tempPath} />
          {points.map((point, index) => (
            <circle
              key={point.minute}
              className={`tc-dot${index === hover ? " active" : ""}`}
              cx={x(point.minute)}
              cy={y(point.value)}
              r={index === hover ? 3.5 : 2}
            />
          ))}
        </svg>
      ) : null}
      <div className="tc-legend">
        <span className="tc-key temp">Routine obs</span>
        <span className="tc-key max">Running max {temp(data.max_so_far, unit)}</span>
        {outlook ? (
          <span className="tc-key band" title="10th–90th percentile of the final high from analog days; dashed line: median">
            Final high p10 {temp(outlook.p10)} · p50 {temp(outlook.p50)} · p90 {temp(outlook.p90)}
          </span>
        ) : (
          <span className="muted">No outlook (not priced)</span>
        )}
        <span className="tc-readout mono">
          {hovered ? `${clockLabel(hovered.minute)} ${temp(hovered.value, unit)}` : `${points.length} reports`}
        </span>
      </div>
    </div>
  );
}

/** Collapsible temperature chart; observations load once the panel opens. */
export function TempPanel({ eventId, defaultOpen = false }: { eventId: string; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const query = useQuery({
    queryKey: queryKeys.observations(eventId),
    queryFn: () => api.observations(eventId),
    enabled: open,
  });
  return (
    <div className={`temp-panel${open ? " open" : ""}`}>
      <button type="button" className="temp-toggle" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
        <span className="temp-caret" aria-hidden="true">
          ▸
        </span>
        Temperature today
      </button>
      {open ? (
        query.isPending ? (
          <div className="temp-chart-empty muted">Loading observations…</div>
        ) : query.isError ? (
          <div className="temp-chart-empty critical-text">{query.error.message}</div>
        ) : (
          <TempChart data={query.data} />
        )
      ) : null}
    </div>
  );
}
