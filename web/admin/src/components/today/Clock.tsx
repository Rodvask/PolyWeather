import { useNow } from "@/lib/live";

const formatters = new Map<string, Intl.DateTimeFormat>();

function formatter(locale: string, timeZone: string): Intl.DateTimeFormat {
  const key = `${locale}|${timeZone}`;
  let value = formatters.get(key);
  if (!value) {
    value = new Intl.DateTimeFormat(locale, {
      timeZone,
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
      timeZoneName: "short",
    });
    formatters.set(key, value);
  }
  return value;
}

function parts(locale: string, timeZone: string, at: number): { time: string; zone: string } {
  const values = formatter(locale, timeZone).formatToParts(at);
  const get = (type: Intl.DateTimeFormatPartTypes) => values.find((part) => part.type === type)?.value ?? "";
  return { time: `${get("hour")}:${get("minute")}`, zone: get("timeZoneName") };
}

/**
 * Station-local `HH:MM` and a short zone name: `EST`/`PDT` in the Americas,
 * `CET`/`GMT` in Europe, otherwise the offset (`UTC+8`).
 */
export function localClock(at: number, timeZone: string): { time: string; zone: string } {
  try {
    let result = parts("en-US", timeZone, at);
    if (/^GMT[+-]/.test(result.zone)) {
      const british = parts("en-GB", timeZone, at);
      if (!/^GMT[+-]/.test(british.zone)) result = british;
    }
    return { time: result.time, zone: result.zone.replace(/^GMT(?=[+-])/, "UTC") };
  } catch {
    return { time: "—", zone: timeZone };
  }
}

/** `5h 12m`, `47m`, `<1m`. */
export function remaining(ms: number): string {
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return "<1m";
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours}h ${String(minutes % 60).padStart(2, "0")}m`;
  return `${Math.floor(hours / 24)}d ${hours % 24}h`;
}

/** Ticking station-local time and countdown to the close of the ladder. */
export function CardClock({
  timeZone,
  closesAt,
  closed,
  fallbackTime,
}: {
  timeZone: string | undefined;
  closesAt: string | null | undefined;
  closed: boolean;
  fallbackTime: string;
}) {
  const now = useNow(15_000);
  const clock = timeZone ? localClock(now, timeZone) : { time: fallbackTime, zone: "local" };
  const closeMs = closesAt ? Date.parse(closesAt) - now : null;
  let countdown: { text: string; tone: string; title: string } | null = null;
  if (closed) {
    countdown = { text: "closed", tone: "muted", title: "The ladder no longer accepts orders" };
  } else if (closeMs !== null && Number.isFinite(closeMs)) {
    const at = closesAt ? new Date(closesAt).toISOString().slice(0, 16).replace("T", " ") : "";
    countdown =
      closeMs > 0
        ? {
            text: `closes in ${remaining(closeMs)}`,
            tone: closeMs < 2 * 3_600_000 ? "warn" : "",
            title: `The local day ends at ${at} UTC; the high is final then`,
          }
        : { text: "awaiting resolution", tone: "muted", title: `The local day ended at ${at} UTC` };
  }
  return (
    <>
      <span className="mono today-clock" title={timeZone}>
        {clock.time} <span className="muted">{clock.zone}</span>
      </span>
      {countdown ? (
        <span className={`today-countdown ${countdown.tone}`} title={countdown.title}>
          {countdown.text}
        </span>
      ) : null}
    </>
  );
}
