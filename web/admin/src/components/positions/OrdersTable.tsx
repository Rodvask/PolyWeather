import { Fragment, useState } from "react";
import { Link } from "react-router-dom";
import type { Order } from "@/api/types";
import { ActionTag, EmptyRow, OrderStatusPill, SideTag } from "@/components/ui";
import { cents, day, dt, hm, isNum, money, prob, shares, signedMoney } from "@/lib/format";
import { cashFlowOf, groupRuns, parseReason, routeLabel, utcDay } from "./model";

const COLUMNS = 9;

/** BUY: model p, lower bound and edge in points. SELL: exit rule and p. */
function ReasonChips({ order }: { order: Order }) {
  const { route, values } = parseReason(order.reason);
  const p = order.prob ?? values.p ?? null;
  if (order.action === "SELL") {
    return (
      <span className="chips">
        {route ? <span className={`chip route route-${route}`}>{routeLabel(route)}</span> : null}
        <span className="chip" title="Model probability for the held side when selling">
          p <b>{prob(p)}</b>
        </span>
        {isNum(values.bid) ? (
          <span className="chip muted-chip" title="Best bid when selling">
            bid <b>{cents(values.bid)}</b>
          </span>
        ) : null}
      </span>
    );
  }
  const lcb = order.prob_lcb ?? values.p_lcb ?? null;
  const edge = values.edge ?? null;
  return (
    <span className="chips">
      <span className="chip" title="Model probability">
        p <b>{prob(p)}</b>
      </span>
      <span className="chip muted-chip" title="Lower confidence bound of p">
        lcb <b>{prob(lcb)}</b>
      </span>
      <span
        className={`chip ${isNum(edge) ? (edge > 0 ? "edge-up" : "edge-down") : ""}`}
        title="Edge: lcb minus the expected cost per share, fees included, in probability points"
      >
        edge <b>{isNum(edge) ? `${edge > 0 ? "+" : "−"}${Math.abs(edge * 100).toFixed(1)} pts` : "—"}</b>
      </span>
    </span>
  );
}

function Fill({ order }: { order: Order }) {
  const requested = order.requested_shares;
  const partial = isNum(requested) && requested > 0 && order.filled_shares > 0 && order.filled_shares < requested;
  return (
    <span className="fill">
      <span className="mono">
        {shares(order.filled_shares)}
        <span className="muted">/{shares(requested)}</span>
      </span>
      {partial ? (
        <span className="fill-bar" title={`${Math.round((order.filled_shares / requested) * 100)}% filled`}>
          <i style={{ width: `${(order.filled_shares / requested) * 100}%` }} />
        </span>
      ) : null}
    </span>
  );
}

function DayRow({ dayKey, orders, today, partial }: { dayKey: string; orders: Order[]; today: string; partial: boolean }) {
  let bought = 0;
  let sold = 0;
  let fees = 0;
  for (const order of orders) {
    fees += order.fee;
    if (order.notional === null) continue;
    if (order.action === "BUY") bought += order.notional;
    else sold += order.notional;
  }
  return (
    <tr className="day-row">
      <td colSpan={COLUMNS}>
        <div className="day-bar">
          <span className="day-name">
            {day(dayKey)}
            {dayKey === today ? <span className="muted"> · today</span> : null}
            {partial ? (
              <span className="muted" title="Older orders of this day are beyond the row limit">
                {" "}
                · partial
              </span>
            ) : null}
          </span>
          <span className="day-stats">
            <span>
              <b>{orders.length}</b> {orders.length === 1 ? "order" : "orders"}
            </span>
            <span title="Filled notional of buys, before fees">
              bought <b className="mono">{money(bought)}</b>
            </span>
            <span title="Filled notional of sells, before fees">
              sold <b className="mono">{money(sold)}</b>
            </span>
            <span>
              fees <b className="mono">{money(fees)}</b>
            </span>
          </span>
        </div>
      </td>
    </tr>
  );
}

function Detail({ order, onCity }: { order: Order; onCity: (city: string) => void }) {
  const fields: [string, string][] = [
    ["Limit", cents(order.limit_price)],
    ["Requested", shares(order.requested_shares)],
    ["Filled", shares(order.filled_shares)],
    ["Avg price", cents(order.avg_price)],
    ["Notional", money(order.notional)],
    ["Fee", money(order.fee)],
    ["Created (UTC)", dt(order.created_at, true)],
    ["Cycle", order.cycle_id === null ? "—" : `#${order.cycle_id}`],
    ["Order id", String(order.order_id)],
    ["Exchange order", order.exchange_order_id ?? "—"],
  ];
  return (
    <div className="order-detail">
      <dl className="order-fields">
        {fields.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd className="mono">{value}</dd>
          </div>
        ))}
      </dl>
      <dl className="order-ids">
        <div>
          <dt>Event</dt>
          <dd className="mono">{order.event_slug}</dd>
        </div>
        <div>
          <dt>Market</dt>
          <dd className="mono">{order.market_id}</dd>
        </div>
        <div>
          <dt>Token</dt>
          <dd className="mono">{order.token_id}</dd>
        </div>
        <div>
          <dt>Reason</dt>
          <dd className="mono reason-raw">{order.reason || "—"}</dd>
        </div>
      </dl>
      <div className="order-links">
        <Link className="button" to={`/?city=${encodeURIComponent(order.city)}`}>
          {order.city} on Today
        </Link>
        <Link className="button" to={`/positions?q=${encodeURIComponent(order.city)}`}>
          Positions in {order.city}
        </Link>
        <button className="button ghost" type="button" onClick={() => onCity(order.city)}>
          Only {order.city} orders
        </button>
      </div>
      {Object.keys(order.detail).length ? <pre className="json">{JSON.stringify(order.detail, null, 2)}</pre> : null}
    </div>
  );
}

export function OrdersTable({
  orders,
  nowIso,
  limited,
  emptyCopy,
  onCity,
}: {
  orders: Order[];
  nowIso: string;
  /** The list hit the row limit, so the oldest day may be incomplete. */
  limited: boolean;
  emptyCopy: string;
  onCity: (city: string) => void;
}) {
  const [expanded, setExpanded] = useState<number | null>(null);
  const today = utcDay(nowIso) ?? "";
  const groups = groupRuns(orders, (order) => utcDay(order.created_at) ?? "—");
  const toggle = (id: number) => setExpanded((current) => (current === id ? null : id));
  return (
    <div className="table-wrap table-scroll tall">
      <table className="data stack orders-table">
        <thead>
          <tr>
            <th>Time</th>
            <th>Market</th>
            <th>Order</th>
            <th>Status</th>
            <th>Signal</th>
            <th className="num">Filled</th>
            <th className="num">Price</th>
            <th className="num" title="Cash out for buys (notional + fee), cash in for sells (notional − fee)">
              Cash flow
            </th>
            <th className="num">Fee</th>
          </tr>
        </thead>
        {groups.length ? (
          groups.map((group, index) => (
            <tbody key={group.key}>
              <DayRow
                dayKey={group.key}
                orders={group.rows}
                today={today}
                partial={limited && index === groups.length - 1}
              />
              {group.rows.map((order) => {
                const open = expanded === order.order_id;
                const flow = cashFlowOf(order);
                return (
                  <Fragment key={order.order_id}>
                    <tr
                      className={`clickable o-row ${open ? "expanded" : ""}`}
                      tabIndex={0}
                      aria-expanded={open}
                      onClick={() => toggle(order.order_id)}
                      onKeyDown={(event) => {
                        if (event.key !== "Enter" && event.key !== " ") return;
                        event.preventDefault();
                        toggle(order.order_id);
                      }}
                    >
                      <td className="c-time mono muted">{hm(order.created_at)}</td>
                      <td className="c-market">
                        <span className="strong">{order.city}</span>
                        <span className="muted"> {day(order.target_date)} </span>
                        <span className="mono">{order.bracket_label}</span>
                      </td>
                      <td className="c-action">
                        <ActionTag action={order.action} /> <SideTag side={order.side} />
                      </td>
                      <td className="c-status">
                        <OrderStatusPill status={order.status} />
                      </td>
                      <td className="c-chips">
                        <ReasonChips order={order} />
                      </td>
                      <td className="c-fill num">
                        <Fill order={order} />
                      </td>
                      <td className="c-price num mono" title={`Limit ${cents(order.limit_price)}`}>
                        {cents(order.avg_price)}
                      </td>
                      <td className="c-flow num">
                        <span className={`flow ${flow === null ? "" : flow < 0 ? "out" : "in"}`}>{signedMoney(flow)}</span>
                      </td>
                      <td className="c-fee num muted">{money(order.fee)}</td>
                    </tr>
                    {open ? (
                      <tr className="detail-row">
                        <td colSpan={COLUMNS}>
                          <Detail order={order} onCity={onCity} />
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                );
              })}
            </tbody>
          ))
        ) : (
          <tbody>
            <EmptyRow colSpan={COLUMNS} title="No orders" copy={emptyCopy} />
          </tbody>
        )}
      </table>
    </div>
  );
}
