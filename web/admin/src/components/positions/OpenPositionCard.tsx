import { Link } from "react-router-dom";
import type { Position, TodayEventExtra } from "@/api/types";
import { localClock, remaining } from "@/components/today/Clock";
import { Pill, SideTag } from "@/components/ui";
import { ago, cents, day, duration, isNum, money, pct, pnlClass, shares, signedMoney, signedPct, temp } from "@/lib/format";
import { entryOf, type HeldContext, isAtRisk } from "./model";

const clamp = (value: number) => Math.min(100, Math.max(0, value * 100));

/**
 * A 0–100¢ track with the entry price, the current bid and the model's fair
 * value for the held side. The band from entry to bid is green when the bid
 * is above the entry and red when below; the hatched zone is below half the
 * entry price ("at risk").
 */
export function PriceTrack({ entry, bid, model }: { entry: number | null; bid: number | null; model: number | null }) {
  const moved = isNum(entry) && isNum(bid) ? bid - entry : null;
  return (
    <div className="ptrack">
      <div
        className="ptrack-bar"
        role="img"
        aria-label={`Entry ${cents(entry)}, bid ${cents(bid)}, model ${pct(model)}`}
      >
        {isNum(entry) ? (
          <span className="ptrack-risk" style={{ width: `${clamp(entry / 2)}%` }} title="Below half the entry price" />
        ) : null}
        {isNum(entry) && isNum(bid) ? (
          <span
            className={`ptrack-move ${pnlClass(moved)}`}
            style={{ left: `${clamp(Math.min(entry, bid))}%`, width: `${Math.abs(clamp(bid) - clamp(entry))}%` }}
          />
        ) : null}
        {isNum(entry) ? <span className="ptrack-mark entry" style={{ left: `${clamp(entry)}%` }} /> : null}
        {isNum(model) ? <span className="ptrack-mark model" style={{ left: `${clamp(model)}%` }} /> : null}
        {isNum(bid) ? <span className={`ptrack-mark bid ${pnlClass(moved)}`} style={{ left: `${clamp(bid)}%` }} /> : null}
      </div>
      <div className="ptrack-scale mono" aria-hidden="true">
        <span>0¢</span>
        <span>50¢</span>
        <span>$1</span>
      </div>
      <div className="ptrack-legend">
        <span title="Average cost per share, fees included">
          <i className="key entry" />
          Entry <b className="mono">{cents(entry)}</b>
        </span>
        <span title="Best bid: what selling now would pay per share">
          <i className={`key bid ${pnlClass(moved)}`} />
          Bid <b className="mono">{cents(bid)}</b>
        </span>
        <span title="Current model probability that the held side pays $1">
          <i className="key model" />
          Model <b className="mono">{pct(model)}</b>
        </span>
      </div>
    </div>
  );
}

function Countdown({ closesAt, closed, now }: { closesAt: string | null | undefined; closed: boolean; now: number }) {
  if (closed) return <span className="pos-countdown muted">ladder closed</span>;
  const closeMs = closesAt ? Date.parse(closesAt) - now : Number.NaN;
  if (!Number.isFinite(closeMs)) return null;
  if (closeMs <= 0) return <span className="pos-countdown muted">awaiting resolution</span>;
  return (
    <span
      className={`pos-countdown${closeMs < 2 * 3_600_000 ? " warn" : ""}`}
      title={`The local day ends at ${new Date(closesAt as string).toISOString().slice(0, 16).replace("T", " ")} UTC`}
    >
      day ends in {remaining(closeMs)}
    </span>
  );
}

export function OpenPositionCard({
  position,
  context,
  extra,
  now,
}: {
  position: Position;
  context: HeldContext | null;
  extra: TodayEventExtra | undefined;
  now: number;
}) {
  const entry = entryOf(position);
  const atRisk = isAtRisk(position);
  const event = context?.event;
  const maxPayout = position.shares;
  const maxProfit = maxPayout - position.cost;
  const maxLoss = position.cost;
  const riskShare = maxProfit + maxLoss > 0 ? (maxLoss / (maxProfit + maxLoss)) * 100 : null;
  const clock = extra?.timezone ? localClock(now, extra.timezone) : event ? { time: event.local_time, zone: "local" } : null;
  const markAge = position.mark_at ? (now - Date.parse(position.mark_at)) / 1000 : null;
  const tone = pnlClass(position.unrealized_pnl);

  return (
    <Link
      to={`/orders?city=${encodeURIComponent(position.city)}`}
      className={`pos-card${atRisk ? " at-risk" : ""}`}
      title={`Show the orders for ${position.city}`}
    >
      <header className="pos-head">
        <div className="pos-title">
          <span className="pos-city">{position.city}</span>
          <span className="pos-date">{day(position.target_date)}</span>
          <SideTag side={position.side} />
          <span className="pos-bracket mono">{position.bracket_label}</span>
        </div>
        {atRisk ? (
          <Pill tone="critical" title="The best bid is below half the entry price">
            At risk
          </Pill>
        ) : null}
      </header>

      <div className="pos-main">
        <div className="pos-pnl">
          <span className={`pos-pnl-value pnl ${tone}`}>{signedMoney(position.unrealized_pnl)}</span>
          <span className={`pos-pnl-pct pnl ${tone}`}>{signedPct(position.unrealized_pct)}</span>
          <span className="pos-label">
            unrealized · marked {money(position.mark_value)}
          </span>
        </div>
        <div className="pos-station">
          <span>
            Now <b className="mono">{temp(event?.current_temp, event?.unit)}</b>
            <span className="pos-sep">·</span>
            High <b className="mono">{temp(event?.max_so_far, event?.unit)}</b>
          </span>
          <span>
            {clock ? (
              <span className="mono" title={extra?.timezone}>
                {clock.time} <span className="muted">{clock.zone}</span>
              </span>
            ) : (
              <span className="muted">local time —</span>
            )}
          </span>
          <Countdown closesAt={extra?.closes_at} closed={event?.status === "closed"} now={now} />
        </div>
      </div>

      <PriceTrack entry={entry} bid={position.mark_bid} model={context?.modelP ?? null} />

      <div className="pos-rr" title="Settling in the money pays the max profit; settling out of the money loses the whole cost">
        <div className="pos-rr-bar" aria-hidden="true">
          {riskShare !== null ? (
            <>
              <i className="win" style={{ width: `${100 - riskShare}%` }} />
              <i className="loss" style={{ width: `${riskShare}%` }} />
            </>
          ) : null}
        </div>
        <div className="pos-rr-text">
          <span>
            Max profit <b className="pnl up">{signedMoney(maxProfit)}</b>
          </span>
          <span className="pos-rr-ratio muted">
            {maxProfit > 0 ? `risk ${(maxLoss / maxProfit).toFixed(1)}× the upside` : null}
          </span>
          <span>
            Max loss <b className="pnl down">{signedMoney(-maxLoss)}</b>
          </span>
        </div>
      </div>

      <dl className="pos-facts">
        <div>
          <dt>Cost</dt>
          <dd className="mono">{money(position.cost)}</dd>
        </div>
        <div>
          <dt>Shares</dt>
          <dd className="mono">{shares(position.shares)}</dd>
        </div>
        <div>
          <dt>Max payout</dt>
          <dd className="mono">{money(maxPayout)}</dd>
        </div>
        <div>
          <dt>Age</dt>
          <dd className="mono">{duration(position.age_s)}</dd>
        </div>
      </dl>
      <footer className="pos-foot">
        <span>{position.mark_at ? `Marked ${ago(markAge)}` : "Unmarked: no bid yet"}</span>
        <span className="pos-foot-link">Orders →</span>
      </footer>
    </Link>
  );
}
