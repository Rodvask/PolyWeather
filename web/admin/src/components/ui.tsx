import type { ReactNode } from "react";
import type { BarChartData, LatestWrites as LatestWritesType, LineChartData, Tone } from "@/api/types";
import { dt, num } from "@/lib/format";

const toneClass = (tone: Tone | string): string => {
  if (tone === "ok" || tone === "warning" || tone === "critical") return tone;
  if (tone === "info") return "info";
  return "neutral";
};

export function Pill({ tone, label }: { tone: Tone | string; label: ReactNode }) {
  return (
    <span className={`pill ${toneClass(tone)}`}>
      <span className="dot" />
      {label}
    </span>
  );
}

export function DecisionPill({ value }: { value: string }) {
  if (value === "BUY") return <Pill tone="ok" label="buy" />;
  if (value === "DUPLICATE_EVENT") return <Pill tone="warning" label="duplicate" />;
  return <Pill tone="neutral" label="no edge" />;
}

export function OutcomePill({ value }: { value: boolean | null }) {
  if (value === null) return <Pill tone="neutral" label="open" />;
  return value ? <Pill tone="ok" label="won" /> : <Pill tone="critical" label="lost" />;
}

export function StatusIcon({ tone }: { tone: string }) {
  if (tone === "ok") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
        <path d="m5 12 4 4L19 6" />
      </svg>
    );
  }
  if (tone === "critical") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M12 8v5" />
        <path d="M12 17h.01" />
        <path d="M10.3 3.8 2.7 17a2 2 0 0 0 1.7 3h15.2a2 2 0 0 0 1.7-3L13.7 3.8a2 2 0 0 0-3.4 0Z" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 8v5" />
      <path d="M12 17h.01" />
      <circle cx="12" cy="12" r="9" />
    </svg>
  );
}

export function Metric({
  label,
  value,
  hint,
  tone = "",
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  tone?: string;
}) {
  return (
    <article className={`metric ${tone}`}>
      <div className="metric-label">{label}</div>
      <div className="metric-value">{value}</div>
      {hint ? <div className="metric-hint">{hint}</div> : null}
    </article>
  );
}

export function PageHead({
  eyebrow,
  title,
  description,
  right,
}: {
  eyebrow: string;
  title: string;
  description: string;
  right?: ReactNode;
}) {
  return (
    <div className="page-head">
      <div>
        <p className="eyebrow">{eyebrow}</p>
        <h1>{title}</h1>
        <p className="sub">{description}</p>
      </div>
      {right ? <div className="page-meta">{right}</div> : null}
    </div>
  );
}

export function EmptyRow({
  colSpan,
  title,
  copy,
}: {
  colSpan: number;
  title: string;
  copy?: string;
}) {
  return (
    <tr>
      <td colSpan={colSpan}>
        <div className="empty">
          <strong>{title}</strong>
          {copy ? <span>{copy}</span> : null}
        </div>
      </td>
    </tr>
  );
}

export function ErrorPanel({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="card">
      <div className="card-body">
        <div className="empty" style={{ padding: "34px 18px" }}>
          <strong>Could not load this view</strong>
          <span>{message}</span>
        </div>
        <div style={{ marginTop: 18 }}>
          <button className="button" type="button" onClick={onRetry}>
            Retry
          </button>
        </div>
      </div>
    </div>
  );
}

export function LoadingPage({ cards = 3 }: { cards?: number }) {
  return (
    <div className="page-loading" aria-busy="true">
      <div className="skeleton" style={{ minHeight: 120 }} />
      {Array.from({ length: cards }).map((_, index) => (
        <div className="skeleton" key={index} style={index === cards - 1 ? { minHeight: 260 } : undefined} />
      ))}
    </div>
  );
}

export function LineChart({
  chart,
  label,
  fillId,
}: {
  chart: LineChartData;
  label: string;
  fillId: string;
}) {
  if (chart.empty) {
    return (
      <div className="empty">
        <strong>No activity in this window</strong>
        <span>The collector may not have written data yet.</span>
      </div>
    );
  }
  const width = chart.width;
  const height = chart.height;
  return (
    <div className="chart">
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={label}>
        <defs>
          <linearGradient id={fillId} x1="0" x2="0" y1="0" y2="1">
            <stop offset="0%" stopColor="var(--accent)" stopOpacity="0.24" />
            <stop offset="100%" stopColor="var(--accent)" stopOpacity="0" />
          </linearGradient>
        </defs>
        <line className="chart-grid" x1="18" x2="802" y1="18" y2="18" />
        <line className="chart-grid" x1="18" x2="802" y1="75" y2="75" />
        <line className="chart-grid" x1="18" x2="802" y1="132" y2="132" />
        <line className="chart-grid" x1="18" x2="802" y1="192" y2="192" />
        <path className="chart-area" d={chart.area ?? ""} fill={`url(#${fillId})`} />
        <path className="chart-line" d={chart.line ?? ""} />
        {chart.last_x !== undefined && chart.last_y !== undefined ? (
          <circle className="chart-dot" cx={chart.last_x} cy={chart.last_y} r="3.5" />
        ) : null}
      </svg>
      <div className="chart-axis">
        {chart.labels.map((item) => (
          <span key={`${item.label}-${item.x}`} style={{ left: `${(item.x / width) * 100}%` }}>
            {item.label}
          </span>
        ))}
      </div>
    </div>
  );
}

export function BarChart({ chart }: { chart: BarChartData }) {
  if (chart.empty) {
    return (
      <div className="empty">
        <strong>No settled paper trades yet</strong>
        <span>P&amp;L arrives after target dates resolve against official observations.</span>
      </div>
    );
  }
  return (
    <div className="chart chart-tall">
      <svg viewBox={`0 0 ${chart.width} ${chart.height}`} role="img" aria-label="Daily paper profit and loss">
        <line className="chart-grid" x1="18" x2="802" y1="18" y2="18" />
        <line className="chart-grid" x1="18" x2="802" y1={chart.zero_y} y2={chart.zero_y} />
        {chart.bars.map((bar) => (
          <rect
            className={`bar ${bar.tone}`}
            x={bar.x}
            y={bar.y}
            width={bar.w}
            height={bar.h}
            rx="3"
            key={`${bar.label}-${bar.x}`}
          >
            <title>{`${bar.label} · ${bar.value.toFixed(2)}`}</title>
          </rect>
        ))}
      </svg>
    </div>
  );
}

export function LatestWrites({ latest }: { latest: LatestWritesType }) {
  return (
    <div className="fact-grid">
      {Object.entries(latest).map(([name, value]) => (
        <div className="fact" key={name}>
          <span>{name.replaceAll("_", " ")}</span>
          <strong className="mono">{dt(value)}</strong>
        </div>
      ))}
    </div>
  );
}

export function CountPills({
  counts,
}: {
  counts: { ok: number; warning: number; critical: number };
}) {
  return (
    <div className="chart-summary">
      <div>
        <strong className="positive">{num(counts.ok)}</strong>
        <span>healthy</span>
      </div>
      <div>
        <strong className="warning-text">{num(counts.warning)}</strong>
        <span>warning</span>
      </div>
      <div>
        <strong className="error-text">{num(counts.critical)}</strong>
        <span>critical</span>
      </div>
    </div>
  );
}
