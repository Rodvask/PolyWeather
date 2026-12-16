import { Children, useCallback, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import type { EventStatus, OrderStatus, PositionStatus, Side, Tone } from "@/api/types";
import { isNum, pnlClass, signedMoney, signedPct } from "@/lib/format";

export function Pill({ tone = "neutral", children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span className={`pill ${tone}`} title={title}>
      {children}
    </span>
  );
}

const EVENT_STATUS: Record<EventStatus, [Tone, string]> = {
  ok: ["ok", "Active"],
  no_obs: ["critical", "No obs"],
  stale_obs: ["warning", "Stale obs"],
  few_analogs: ["warning", "Few analogs"],
  closed: ["neutral", "Closed"],
  not_started: ["info", "Not started"],
};

export function eventStatusLabel(status: string): string {
  return EVENT_STATUS[status as EventStatus]?.[1] ?? status;
}

export function EventStatusPill({ status }: { status: string }) {
  const [tone, label] = EVENT_STATUS[status as EventStatus] ?? ["neutral", status];
  return <Pill tone={tone}>{label}</Pill>;
}

const ORDER_STATUS: Record<OrderStatus, [Tone, string]> = {
  filled: ["ok", "Filled"],
  partial: ["info", "Partial"],
  unfilled: ["neutral", "Unfilled"],
  rejected: ["warning", "Rejected"],
  error: ["critical", "Error"],
};

export function orderStatusLabel(status: string): string {
  return ORDER_STATUS[status as OrderStatus]?.[1] ?? status;
}

export function OrderStatusPill({ status }: { status: string }) {
  const [tone, label] = ORDER_STATUS[status as OrderStatus] ?? ["neutral", status];
  return <Pill tone={tone}>{label}</Pill>;
}

const POSITION_STATUS: Record<PositionStatus, [Tone, string]> = {
  open: ["info", "Open"],
  closed: ["neutral", "Closed"],
  settled: ["neutral", "Settled"],
};

export function PositionStatusPill({ status }: { status: string }) {
  const [tone, label] = POSITION_STATUS[status as PositionStatus] ?? ["neutral", status];
  return <Pill tone={tone}>{label}</Pill>;
}

export function SideTag({ side }: { side: Side | string }) {
  return <span className={`side side-${side === "YES" ? "yes" : "no"}`}>{side}</span>;
}

export function ActionTag({ action }: { action: string }) {
  return <span className={`action action-${action === "BUY" ? "buy" : "sell"}`}>{action === "BUY" ? "BUY" : "SELL"}</span>;
}

/** Signed P&L coloured green/red. */
export function Pnl({ value, kind = "money" }: { value: number | null | undefined; kind?: "money" | "pct" }) {
  if (!isNum(value)) return <span className="muted">—</span>;
  return <span className={`pnl ${pnlClass(value)}`}>{kind === "pct" ? signedPct(value) : signedMoney(value)}</span>;
}

export function Kpi({
  label,
  value,
  sub,
  tone,
  className,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  tone?: string;
  className?: string;
}) {
  return (
    <div className={`kpi ${tone ?? ""} ${className ?? ""}`.trim()}>
      <div className="kpi-label">{label}</div>
      <div className="kpi-value">{value}</div>
      <div className="kpi-sub">{sub ?? "\u00a0"}</div>
    </div>
  );
}

/** Packs KPI cells into balanced rows: as few rows as fit, with even cell widths per row. */
export function KpiStrip({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLElement>(null);
  const items = Children.toArray(children);
  const count = items.length;
  const [cols, setCols] = useState(count);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || !count) return;
    const update = () => {
      const width = el.clientWidth;
      if (!width) return;
      const maxCols = Math.min(
        count,
        width <= 540 ? 2 : width <= 760 ? 3 : Math.max(1, Math.floor(width / 120)),
      );
      const rows = Math.ceil(count / maxCols);
      const minCols = Math.ceil(count / rows);
      let best = maxCols;
      let bestRatio = Infinity;
      for (let candidate = minCols; candidate <= maxCols; candidate++) {
        let narrowest = Infinity;
        let widest = 0;
        for (let row = 0; row < rows; row++) {
          const rowCount = Math.min(candidate, count - row * candidate);
          const rowWidth = width / rowCount;
          narrowest = Math.min(narrowest, rowWidth);
          widest = Math.max(widest, rowWidth);
        }
        const ratio = widest / narrowest;
        if (ratio < bestRatio - 1e-6) {
          bestRatio = ratio;
          best = candidate;
        }
      }
      setCols((current) => (current === best ? current : best));
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, [count]);
  const rows: ReactNode[][] = [];
  for (let index = 0; index < count; index += cols) {
    rows.push(items.slice(index, index + cols));
  }
  return (
    <section className="kpi-strip" ref={ref}>
      {rows.map((row, index) => (
        <div className="kpi-row" key={index}>
          {row}
        </div>
      ))}
    </section>
  );
}

export function PageHead({ title, sub, right }: { title: string; sub?: ReactNode; right?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {sub ? <p className="page-sub">{sub}</p> : null}
      </div>
      {right ? <div className="page-right">{right}</div> : null}
    </div>
  );
}

export function Card({
  title,
  sub,
  actions,
  children,
  flush = false,
  className = "",
}: {
  title?: ReactNode;
  sub?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  flush?: boolean;
  className?: string;
}) {
  return (
    <section className={`card ${className}`}>
      {title || actions ? (
        <header className="card-head">
          <div>
            {title ? <h2 className="card-title">{title}</h2> : null}
            {sub ? <p className="card-sub">{sub}</p> : null}
          </div>
          {actions ? <div className="card-actions">{actions}</div> : null}
        </header>
      ) : null}
      <div className={flush ? "card-body flush" : "card-body"}>{children}</div>
    </section>
  );
}

/** The one empty state: title, optional explanation and optional action, centred. */
export function Empty({ title, copy, action }: { title: string; copy?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <strong>{title}</strong>
      {copy ? <span>{copy}</span> : null}
      {action}
    </div>
  );
}

export function EmptyRow({ colSpan, title, copy }: { colSpan: number; title: string; copy?: ReactNode }) {
  return (
    <tr className="empty-row">
      <td colSpan={colSpan}>
        <Empty title={title} copy={copy} />
      </td>
    </tr>
  );
}

export function ErrorPanel({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="card" role="alert">
      <Empty
        title="Could not load this view"
        copy={message}
        action={
          <button className="button" type="button" onClick={onRetry}>
            Retry
          </button>
        }
      />
    </div>
  );
}

export function LoadingPage({ cards = 3 }: { cards?: number }) {
  return (
    <div className="page-loading" aria-busy="true">
      <div className="skeleton" style={{ minHeight: 72 }} />
      {Array.from({ length: cards }).map((_, index) => (
        <div className="skeleton" key={index} style={index === cards - 1 ? { minHeight: 260 } : undefined} />
      ))}
    </div>
  );
}

/** Scrollable table region; fades its bottom edge while rows remain below. */
export function ScrollTable({
  short = false,
  tall = false,
  children,
}: {
  short?: boolean;
  tall?: boolean;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [moreBelow, setMoreBelow] = useState(false);
  const measure = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    setMoreBelow(el.scrollHeight - el.scrollTop - el.clientHeight > 1);
  }, []);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    measure();
    el.addEventListener("scroll", measure, { passive: true });
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => {
      el.removeEventListener("scroll", measure);
      observer.disconnect();
    };
  }, [measure]);
  useLayoutEffect(measure);
  const classes = ["table-wrap", "table-scroll", short ? "short" : "", tall ? "tall" : "", moreBelow ? "has-more" : ""]
    .filter(Boolean)
    .join(" ");
  return (
    <div ref={ref} className={classes}>
      {children}
    </div>
  );
}

export function Segmented<T extends string>({
  options,
  value,
  onChange,
  label,
}: {
  options: { value: T; label: ReactNode }[];
  value: T;
  onChange: (value: T) => void;
  label: string;
}) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          className={option.value === value ? "active" : ""}
          aria-pressed={option.value === value}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export function Toggle({ checked, onChange, label }: { checked: boolean; onChange: (value: boolean) => void; label: string }) {
  return (
    <label className="toggle">
      <input type="checkbox" checked={checked} onChange={(event) => onChange(event.target.checked)} />
      <span>{label}</span>
    </label>
  );
}
