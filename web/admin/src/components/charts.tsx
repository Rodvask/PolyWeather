import { useLayoutEffect, useMemo, useRef, useState, type PointerEvent, type RefObject } from "react";

export type ChartTone = "accent" | "up" | "down" | "muted";

export interface XY {
  x: number;
  y: number;
}

export interface Series {
  label: string;
  points: XY[];
  tone: ChartTone;
  area?: boolean;
}

const PAD = { top: 10, right: 14, bottom: 22, left: 58 };

/** Axis labels in UTC: clock time for intraday spans, `MM-DD` beyond two days. */
export function timeAxisFormat(points: XY[]): (value: number) => string {
  const span = points.length ? points[points.length - 1].x - points[0].x : 0;
  return (value: number) => {
    const iso = new Date(value).toISOString();
    return span > 2 * 86_400_000 ? iso.slice(5, 10) : `${iso.slice(5, 10)} ${iso.slice(11, 16)}`;
  };
}

export function curveSeries(points: { at: string; equity: number | null }[]): XY[] {
  return points.flatMap((point) => (point.equity === null ? [] : [{ x: Date.parse(point.at), y: point.equity }]));
}

function useWidth<T extends HTMLElement>(): [RefObject<T | null>, number] {
  const ref = useRef<T>(null);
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

function niceStep(range: number, count: number): number {
  const raw = range / Math.max(1, count);
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const residual = raw / magnitude;
  const nice = residual >= 5 ? 10 : residual >= 2 ? 5 : residual >= 1 ? 2 : 1;
  return nice * magnitude;
}

function yTicks(min: number, max: number, count = 4): number[] {
  if (max - min <= 0) return [min];
  const step = niceStep(max - min, count);
  const ticks: number[] = [];
  for (let value = Math.ceil(min / step) * step; value <= max + step * 1e-9; value += step) {
    ticks.push(Math.abs(value) < step * 1e-9 ? 0 : value);
  }
  return ticks;
}

function nearestIndex(points: XY[], x: number): number {
  let lo = 0;
  let hi = points.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (points[mid].x < x) lo = mid;
    else hi = mid;
  }
  return Math.abs(points[lo].x - x) <= Math.abs(points[hi].x - x) ? lo : hi;
}

export function LineChart({
  series,
  height = 220,
  yFormat,
  xFormat,
  reference,
  includeZero = false,
  label,
  empty = "No data yet",
}: {
  series: Series[];
  height?: number;
  yFormat: (value: number) => string;
  xFormat: (value: number) => string;
  reference?: { y: number; label: string };
  includeZero?: boolean;
  label: string;
  empty?: string;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const primary = series[0]?.points ?? [];

  const geometry = useMemo(() => {
    const all = series.flatMap((item) => item.points);
    if (!all.length || width <= 0) return null;
    let xMin = Math.min(...all.map((point) => point.x));
    let xMax = Math.max(...all.map((point) => point.x));
    const ys = all.map((point) => point.y);
    if (reference) ys.push(reference.y);
    if (includeZero) ys.push(0);
    let yMin = Math.min(...ys);
    let yMax = Math.max(...ys);
    if (yMax - yMin < 1e-9) {
      const pad = Math.abs(yMax) * 0.01 || 1;
      yMin -= pad;
      yMax += pad;
    } else {
      const pad = (yMax - yMin) * 0.08;
      yMin = includeZero && yMin >= 0 ? yMin : yMin - pad;
      yMax = includeZero && yMax <= 0 ? yMax : yMax + pad;
    }
    if (xMax === xMin) {
      xMin -= 1;
      xMax += 1;
    }
    const innerW = Math.max(10, width - PAD.left - PAD.right);
    const innerH = height - PAD.top - PAD.bottom;
    const sx = (x: number) => PAD.left + ((x - xMin) / (xMax - xMin)) * innerW;
    const sy = (y: number) => PAD.top + (1 - (y - yMin) / (yMax - yMin)) * innerH;
    const paths = series.map((item) => {
      const line = item.points
        .map((point, index) => `${index ? "L" : "M"}${sx(point.x).toFixed(1)},${sy(point.y).toFixed(1)}`)
        .join("");
      const base = sy(includeZero ? 0 : yMin);
      const area =
        item.area && item.points.length
          ? `${line}L${sx(item.points[item.points.length - 1].x).toFixed(1)},${base.toFixed(1)}L${sx(item.points[0].x).toFixed(1)},${base.toFixed(1)}Z`
          : null;
      return { line, area, tone: item.tone };
    });
    const xTickCount = Math.max(2, Math.min(6, Math.floor(innerW / 130)));
    const xTicks = Array.from({ length: xTickCount }, (_, index) => xMin + ((xMax - xMin) * index) / (xTickCount - 1));
    return { sx, sy, paths, yTicks: yTicks(yMin, yMax), xTicks, xMin, xMax, innerW };
  }, [series, width, height, reference, includeZero]);

  const onMove = (event: PointerEvent<SVGSVGElement>) => {
    if (!geometry || !primary.length) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const x = geometry.xMin + ((px - PAD.left) / geometry.innerW) * (geometry.xMax - geometry.xMin);
    setHover(nearestIndex(primary, x));
  };

  const hovered = hover !== null && primary[hover] ? primary[hover] : null;

  return (
    <div className="chart" ref={ref} style={{ height }}>
      {!primary.length ? (
        <div className="chart-empty">{empty}</div>
      ) : geometry ? (
        <>
          <svg
            width={width}
            height={height}
            role="img"
            aria-label={label}
            onPointerMove={onMove}
            onPointerLeave={() => setHover(null)}
          >
            {geometry.yTicks.map((tick) => (
              <g key={tick}>
                <line className="grid" x1={PAD.left} x2={width - PAD.right} y1={geometry.sy(tick)} y2={geometry.sy(tick)} />
                <text className="axis" x={PAD.left - 8} y={geometry.sy(tick) + 3} textAnchor="end">
                  {yFormat(tick)}
                </text>
              </g>
            ))}
            {geometry.xTicks.map((tick, index) => (
              <text
                key={tick}
                className="axis"
                x={geometry.sx(tick)}
                y={height - 6}
                textAnchor={index === 0 ? "start" : index === geometry.xTicks.length - 1 ? "end" : "middle"}
              >
                {xFormat(tick)}
              </text>
            ))}
            {reference ? (
              <g>
                <line
                  className="reference"
                  x1={PAD.left}
                  x2={width - PAD.right}
                  y1={geometry.sy(reference.y)}
                  y2={geometry.sy(reference.y)}
                />
                <text className="axis reference-label" x={width - PAD.right} y={geometry.sy(reference.y) - 4} textAnchor="end">
                  {reference.label}
                </text>
              </g>
            ) : null}
            {geometry.paths.map((path, index) => (
              <g key={index}>
                {path.area ? <path className={`area ${path.tone}`} d={path.area} /> : null}
                <path className={`line ${path.tone}`} d={path.line} />
              </g>
            ))}
            {hovered ? (
              <g>
                <line
                  className="crosshair"
                  x1={geometry.sx(hovered.x)}
                  x2={geometry.sx(hovered.x)}
                  y1={PAD.top}
                  y2={height - PAD.bottom}
                />
                {series.map((item, index) => {
                  const point = item.points[nearestIndex(item.points, hovered.x)];
                  return point ? (
                    <circle key={index} className={`dot ${item.tone}`} cx={geometry.sx(point.x)} cy={geometry.sy(point.y)} r={3.5} />
                  ) : null;
                })}
              </g>
            ) : null}
          </svg>
          {hovered ? (
            <div
              className="chart-tip"
              style={{
                left: Math.min(Math.max(geometry.sx(hovered.x), 90), width - 90),
              }}
            >
              <div className="chart-tip-x">{xFormat(hovered.x)}</div>
              {series.map((item) => {
                const point = item.points.length ? item.points[nearestIndex(item.points, hovered.x)] : null;
                return point ? (
                  <div key={item.label} className="chart-tip-row">
                    <span className={`swatch ${item.tone}`} />
                    <span>{item.label}</span>
                    <strong>{yFormat(point.y)}</strong>
                  </div>
                ) : null;
              })}
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

export interface Bar {
  key: string;
  label: string;
  value: number;
  detail?: string;
}

export function BarChart({
  bars,
  height = 200,
  yFormat,
  label,
  empty = "No data yet",
}: {
  bars: Bar[];
  height?: number;
  yFormat: (value: number) => string;
  label: string;
  empty?: string;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);

  const geometry = useMemo(() => {
    if (!bars.length || width <= 0) return null;
    const values = bars.map((bar) => bar.value);
    let yMin = Math.min(0, ...values);
    let yMax = Math.max(0, ...values);
    if (yMax - yMin < 1e-9) {
      yMin = -1;
      yMax = 1;
    }
    const innerW = Math.max(10, width - PAD.left - PAD.right);
    const innerH = height - PAD.top - PAD.bottom;
    const sy = (y: number) => PAD.top + (1 - (y - yMin) / (yMax - yMin)) * innerH;
    const slot = innerW / bars.length;
    const barW = Math.max(2, Math.min(28, slot * 0.7));
    const labelEvery = Math.max(1, Math.ceil(bars.length / Math.max(1, Math.floor(innerW / 70))));
    return { sy, slot, barW, ticks: yTicks(yMin, yMax), labelEvery };
  }, [bars, width, height]);

  const hovered = hover !== null ? bars[hover] : null;

  return (
    <div className="chart" ref={ref} style={{ height }}>
      {!bars.length ? (
        <div className="chart-empty">{empty}</div>
      ) : geometry ? (
        <>
          <svg width={width} height={height} role="img" aria-label={label} onPointerLeave={() => setHover(null)}>
            {geometry.ticks.map((tick) => (
              <g key={tick}>
                <line className="grid" x1={PAD.left} x2={width - PAD.right} y1={geometry.sy(tick)} y2={geometry.sy(tick)} />
                <text className="axis" x={PAD.left - 8} y={geometry.sy(tick) + 3} textAnchor="end">
                  {yFormat(tick)}
                </text>
              </g>
            ))}
            <line className="zero" x1={PAD.left} x2={width - PAD.right} y1={geometry.sy(0)} y2={geometry.sy(0)} />
            {bars.map((bar, index) => {
              const center = PAD.left + geometry.slot * (index + 0.5);
              const top = geometry.sy(Math.max(0, bar.value));
              const bottom = geometry.sy(Math.min(0, bar.value));
              return (
                <g key={bar.key} onPointerEnter={() => setHover(index)}>
                  <rect
                    className="hit"
                    x={center - geometry.slot / 2}
                    y={PAD.top}
                    width={geometry.slot}
                    height={height - PAD.top - PAD.bottom}
                  />
                  <rect
                    className={`bar ${bar.value >= 0 ? "up" : "down"} ${hover === index ? "active" : ""}`}
                    x={center - geometry.barW / 2}
                    y={top}
                    width={geometry.barW}
                    height={Math.max(1, bottom - top)}
                    rx={2}
                  />
                  {index % geometry.labelEvery === 0 ? (
                    <text className="axis" x={center} y={height - 6} textAnchor="middle">
                      {bar.label}
                    </text>
                  ) : null}
                </g>
              );
            })}
          </svg>
          {hovered && hover !== null ? (
            <div
              className="chart-tip"
              style={{ left: Math.min(Math.max(PAD.left + geometry.slot * (hover + 0.5), 90), width - 90) }}
            >
              <div className="chart-tip-x">{hovered.label}</div>
              <div className="chart-tip-row">
                <span className={`swatch ${hovered.value >= 0 ? "up" : "down"}`} />
                <strong>{yFormat(hovered.value)}</strong>
              </div>
              {hovered.detail ? <div className="chart-tip-detail">{hovered.detail}</div> : null}
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

export interface BarGroup {
  key: string;
  label: string;
  /** One value per series; null leaves the slot empty. */
  values: (number | null)[];
  detail?: string;
}

/** Side-by-side bars per group on a fixed 0..yMax scale, with a legend. */
export function GroupedBarChart({
  groups,
  series,
  height = 200,
  yMax = 1,
  yFormat,
  label,
  empty = "No data yet",
}: {
  groups: BarGroup[];
  series: { label: string; tone: ChartTone }[];
  height?: number;
  yMax?: number;
  yFormat: (value: number) => string;
  label: string;
  empty?: string;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);

  const geometry = useMemo(() => {
    if (!groups.length || width <= 0) return null;
    const innerW = Math.max(10, width - PAD.left - PAD.right);
    const innerH = height - PAD.top - PAD.bottom;
    const sy = (y: number) => PAD.top + (1 - Math.min(y, yMax) / yMax) * innerH;
    const slot = innerW / groups.length;
    const barW = Math.max(3, Math.min(22, (slot * 0.75) / Math.max(1, series.length)));
    return { sy, slot, barW, ticks: yTicks(0, yMax) };
  }, [groups, series.length, width, height, yMax]);

  const hovered = hover !== null ? groups[hover] : null;

  return (
    <div className="chart-block">
      <div className="chart" ref={ref} style={{ height }}>
        {!groups.length ? (
          <div className="chart-empty">{empty}</div>
        ) : geometry ? (
          <>
            <svg width={width} height={height} role="img" aria-label={label} onPointerLeave={() => setHover(null)}>
              {geometry.ticks.map((tick) => (
                <g key={tick}>
                  <line className="grid" x1={PAD.left} x2={width - PAD.right} y1={geometry.sy(tick)} y2={geometry.sy(tick)} />
                  <text className="axis" x={PAD.left - 8} y={geometry.sy(tick) + 3} textAnchor="end">
                    {yFormat(tick)}
                  </text>
                </g>
              ))}
              {groups.map((group, index) => {
                const center = PAD.left + geometry.slot * (index + 0.5);
                const start = center - (geometry.barW * series.length) / 2;
                return (
                  <g key={group.key} onPointerEnter={() => setHover(index)}>
                    <rect
                      className="hit"
                      x={center - geometry.slot / 2}
                      y={PAD.top}
                      width={geometry.slot}
                      height={height - PAD.top - PAD.bottom}
                    />
                    {group.values.map((value, item) => {
                      if (value === null) return null;
                      const top = geometry.sy(value);
                      return (
                        <rect
                          key={item}
                          className={`bar ${series[item]?.tone ?? "muted"} ${hover === index ? "active" : ""}`}
                          x={start + geometry.barW * item + 1}
                          y={top}
                          width={geometry.barW - 2}
                          height={Math.max(1, geometry.sy(0) - top)}
                          rx={2}
                        />
                      );
                    })}
                    <text className="axis" x={center} y={height - 6} textAnchor="middle">
                      {group.label}
                    </text>
                  </g>
                );
              })}
            </svg>
            {hovered && hover !== null ? (
              <div
                className="chart-tip"
                style={{ left: Math.min(Math.max(PAD.left + geometry.slot * (hover + 0.5), 90), width - 90) }}
              >
                <div className="chart-tip-x">{hovered.label}</div>
                {series.map((item, index) => {
                  const value = hovered.values[index];
                  return (
                    <div key={item.label} className="chart-tip-row">
                      <span className={`swatch ${item.tone}`} />
                      <span>{item.label}</span>
                      <strong>{value === null || value === undefined ? "—" : yFormat(value)}</strong>
                    </div>
                  );
                })}
                {hovered.detail ? <div className="chart-tip-detail">{hovered.detail}</div> : null}
              </div>
            ) : null}
          </>
        ) : null}
      </div>
      <div className="chart-legend">
        {series.map((item) => (
          <span key={item.label}>
            <span className={`swatch ${item.tone}`} />
            {item.label}
          </span>
        ))}
      </div>
    </div>
  );
}
