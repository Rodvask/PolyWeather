function asDate(value: string | null | undefined): Date | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function dt(value: string | null | undefined, withSeconds = false): string {
  const date = asDate(value);
  if (!date) return "—";
  const iso = date.toISOString();
  const base = `${iso.slice(0, 10)} ${iso.slice(11, 16)}`;
  return withSeconds ? `${base}:${iso.slice(17, 19)}` : base;
}

export function date(value: string | null | undefined): string {
  const parsed = asDate(value);
  return parsed ? parsed.toISOString().slice(0, 10) : "—";
}

export function age(value: string | null | undefined): string {
  const parsed = asDate(value);
  if (!parsed) return "—";
  const seconds = (Date.now() - parsed.getTime()) / 1000;
  const future = seconds < 0;
  const absolute = Math.abs(seconds);
  let label: string;
  if (absolute < 60) label = `${absolute.toFixed(0)}s`;
  else if (absolute < 3600) label = `${(absolute / 60).toFixed(0)}m`;
  else if (absolute < 86_400) label = `${(absolute / 3600).toFixed(1)}h`;
  else label = `${(absolute / 86_400).toFixed(1)}d`;
  return future ? `in ${label}` : `${label} ago`;
}

export function duration(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  if (value < 60) return `${value.toFixed(0)}s`;
  if (value < 3600) return `${(value / 60).toFixed(0)}m`;
  if (value < 86_400) return `${(value / 3600).toFixed(1)}h`;
  return `${(value / 86_400).toFixed(1)}d`;
}

export function money(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
  }).format(value);
}

export function num(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat("en-US").format(value);
}

export function pct(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${(value * 100).toFixed(1)}%`;
}

export function decimal(value: number | null | undefined, places = 4): string {
  if (value === null || value === undefined) return "—";
  return value.toFixed(places);
}

export function truncate(value: string, length: number): string {
  return value.length > length ? `${value.slice(0, length)}…` : value;
}

export function titleCase(value: string): string {
  return value
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

export function pnlTone(value: number | null | undefined): string {
  if (value === null || value === undefined || value === 0) return "muted";
  return value > 0 ? "positive" : "negative";
}
