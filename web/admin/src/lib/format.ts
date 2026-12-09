// Numbers and dates use the en-US locale. All
// timestamps are shown in UTC unless a station-local time comes from the API.

type Num = number | null | undefined;

const MINUS = "\u2212";

function asDate(value: string | null | undefined): Date | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

const usd = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const integer = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

export function isNum(value: Num): value is number {
  return value !== null && value !== undefined && Number.isFinite(value);
}

/** `2026-12-09 14:05` in UTC. */
export function dt(value: string | null | undefined, withSeconds = false): string {
  const date = asDate(value);
  if (!date) return "—";
  const iso = date.toISOString();
  const base = `${iso.slice(0, 10)} ${iso.slice(11, 16)}`;
  return withSeconds ? `${base}:${iso.slice(17, 19)}` : base;
}

/** `12-09 14:05` in UTC, for dense tables. */
export function shortDt(value: string | null | undefined): string {
  const date = asDate(value);
  if (!date) return "—";
  const iso = date.toISOString();
  return `${iso.slice(5, 10)} ${iso.slice(11, 16)}`;
}

export function hm(value: string | null | undefined): string {
  const date = asDate(value);
  return date ? date.toISOString().slice(11, 16) : "—";
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** `Dec 09` from a `YYYY-MM-DD` date. */
export function day(value: string | null | undefined): string {
  if (!value) return "—";
  const [, month, dom] = value.split("-");
  const name = MONTHS[Number(month) - 1];
  return name ? `${name} ${dom}` : value;
}

export function duration(seconds: Num): string {
  if (!isNum(seconds)) return "—";
  const value = Math.abs(seconds);
  if (value < 1) return `${(value * 1000).toFixed(0)} ms`;
  if (value < 60) return `${value.toFixed(value < 10 ? 1 : 0)} s`;
  if (value < 3600) return `${Math.floor(value / 60)} min`;
  if (value < 86_400) {
    const hours = Math.floor(value / 3600);
    const minutes = Math.floor((value % 3600) / 60);
    return minutes ? `${hours} h ${minutes} min` : `${hours} h`;
  }
  return `${(value / 86_400).toFixed(1)} d`;
}

export function ago(seconds: Num): string {
  if (!isNum(seconds)) return "—";
  return seconds < 0 ? `in ${duration(seconds)}` : `${duration(seconds)} ago`;
}

export function money(value: Num): string {
  if (!isNum(value)) return "—";
  const text = `$${usd.format(Math.abs(value))}`;
  return value < 0 ? `${MINUS}${text}` : text;
}

export function signedMoney(value: Num): string {
  if (!isNum(value)) return "—";
  if (Math.abs(value) < 0.005) return "$0.00";
  return `${value > 0 ? "+" : MINUS}$${usd.format(Math.abs(value))}`;
}

export function num(value: Num, places = 0): string {
  if (!isNum(value)) return "—";
  if (places === 0) return integer.format(value);
  return value.toLocaleString("en-US", { minimumFractionDigits: places, maximumFractionDigits: places });
}

/** Shares: at most two decimals, trailing zeros dropped. */
export function shares(value: Num): string {
  if (!isNum(value)) return "—";
  return value.toLocaleString("en-US", { maximumFractionDigits: 2 });
}

export function pct(value: Num, places = 1): string {
  if (!isNum(value)) return "—";
  const text = `${Math.abs(value * 100).toFixed(places)}%`;
  return value < 0 ? `${MINUS}${text}` : text;
}

export function signedPct(value: Num, places = 1): string {
  if (!isNum(value)) return "—";
  if (Math.abs(value) < 0.5 * 10 ** -(places + 2)) return `${(0).toFixed(places)}%`;
  return `${value > 0 ? "+" : MINUS}${Math.abs(value * 100).toFixed(places)}%`;
}

/** A contract price in cents: 0.425 -> `42.5¢`, 0.74 -> `74¢`. */
export function cents(value: Num): string {
  const text = centsValue(value);
  return text === "—" ? text : `${text}¢`;
}

/** Bare cents without the sign, for dense quote cells: 0.999 -> `99.9`. */
export function centsValue(value: Num): string {
  if (!isNum(value)) return "—";
  const text = (value * 100).toFixed(1);
  return text.endsWith(".0") ? text.slice(0, -2) : text;
}

/** Model probability: 0.7031 -> `70.3`. */
export function prob(value: Num): string {
  if (!isNum(value)) return "—";
  return (value * 100).toFixed(1);
}

export function temp(value: Num, unit?: string): string {
  if (!isNum(value)) return "—";
  const text = Number.isInteger(value) ? String(value) : value.toFixed(1);
  return unit ? `${text}°${unit}` : `${text}°`;
}

export function pnlClass(value: Num): string {
  if (!isNum(value) || Math.abs(value) < 0.005) return "flat";
  return value > 0 ? "up" : "down";
}
