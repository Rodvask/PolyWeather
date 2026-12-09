import { Fragment, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { OrderAction, OrderFilters, OrderStatus } from "@/api/types";
import {
  ActionTag,
  Card,
  EmptyRow,
  ErrorPanel,
  LoadingPage,
  OrderStatusPill,
  PageHead,
  Segmented,
  SideTag,
  orderStatusLabel,
} from "@/components/ui";
import { cents, day, money, prob, shares, shortDt } from "@/lib/format";
import { useMode } from "@/lib/mode";

const ACTIONS: OrderAction[] = ["BUY", "SELL"];
const STATUSES: OrderStatus[] = ["filled", "partial", "unfilled", "rejected", "error"];
const LIMITS = [100, 500, 2000];

export function OrdersPage() {
  const mode = useMode();
  const [params, setParams] = useSearchParams();
  const [expanded, setExpanded] = useState<number | null>(null);
  const action = ACTIONS.find((value) => value === params.get("action"));
  const status = STATUSES.find((value) => value === params.get("status"));
  const limit = LIMITS.find((value) => String(value) === params.get("limit")) ?? 500;
  const filters: OrderFilters = { city: params.get("city") ?? undefined, action, status, limit };
  const query = useQuery({
    queryKey: queryKeys.orders(mode, filters),
    queryFn: () => api.orders(mode, filters),
    placeholderData: keepPreviousData,
  });

  const setFilter = (key: string, value: string | undefined) =>
    setParams((current) => {
      const next = new URLSearchParams(current);
      if (value) next.set(key, value);
      else next.delete(key);
      return next;
    });

  if (query.isPending) return <LoadingPage cards={2} />;
  if (query.isError) return <ErrorPanel message={query.error.message} onRetry={() => void query.refetch()} />;
  const { orders, facets } = query.data;

  return (
    <>
      <PageHead
        title="Orders"
        sub="Every buy or sell attempt by the engine, with its reason. Times in UTC."
        right={<span className="muted">{facets.total} orders in total</span>}
      />
      <div className="filters toolbar">
        <select
          className="input"
          value={filters.city ?? ""}
          onChange={(event) => setFilter("city", event.target.value || undefined)}
          aria-label="City"
        >
          <option value="">All cities</option>
          {Object.entries(facets.cities).map(([city, count]) => (
            <option key={city} value={city}>
              {city} ({count})
            </option>
          ))}
        </select>
        <Segmented
          label="Action"
          value={action ?? "all"}
          onChange={(value) => setFilter("action", value === "all" ? undefined : value)}
          options={[
            { value: "all", label: "All" },
            { value: "BUY", label: `Buys (${facets.actions.BUY ?? 0})` },
            { value: "SELL", label: `Sells (${facets.actions.SELL ?? 0})` },
          ]}
        />
        <select
          className="input"
          value={status ?? ""}
          onChange={(event) => setFilter("status", event.target.value || undefined)}
          aria-label="Status"
        >
          <option value="">All statuses</option>
          {STATUSES.map((value) => (
            <option key={value} value={value}>
              {orderStatusLabel(value)} ({facets.statuses[value] ?? 0})
            </option>
          ))}
        </select>
        <select
          className="input"
          value={limit}
          onChange={(event) => setFilter("limit", event.target.value === "500" ? undefined : event.target.value)}
          aria-label="Limit"
        >
          {LIMITS.map((value) => (
            <option key={value} value={value}>
              Last {value}
            </option>
          ))}
        </select>
        {filters.city || action || status ? (
          <button
            className="button ghost"
            type="button"
            onClick={() =>
              setParams((current) => {
                const next = new URLSearchParams(current);
                for (const key of ["city", "action", "status"]) next.delete(key);
                return next;
              })
            }
          >
            Clear filters
          </button>
        ) : null}
      </div>
      <Card flush>
        <div className="table-wrap table-scroll tall">
          <table className="data">
            <thead>
              <tr>
                <th>Time</th>
                <th>City</th>
                <th>Date</th>
                <th>Bracket</th>
                <th>Action</th>
                <th>Side</th>
                <th>Status</th>
                <th className="num">p</th>
                <th className="num">lcb</th>
                <th className="num">Limit</th>
                <th className="num">Requested</th>
                <th className="num">Filled</th>
                <th className="num">Price</th>
                <th className="num">Notional</th>
                <th className="num">Fee</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {orders.length ? (
                orders.map((order) => (
                  <Fragment key={order.order_id}>
                    <tr
                      className={`clickable ${expanded === order.order_id ? "expanded" : ""}`}
                      tabIndex={0}
                      aria-expanded={expanded === order.order_id}
                      onClick={() => setExpanded(expanded === order.order_id ? null : order.order_id)}
                      onKeyDown={(event) => {
                        if (event.key !== "Enter" && event.key !== " ") return;
                        event.preventDefault();
                        setExpanded(expanded === order.order_id ? null : order.order_id);
                      }}
                    >
                      <td className="mono muted">{shortDt(order.created_at)}</td>
                      <td className="strong">{order.city}</td>
                      <td className="mono">{day(order.target_date)}</td>
                      <td className="mono">{order.bracket_label}</td>
                      <td>
                        <ActionTag action={order.action} />
                      </td>
                      <td>
                        <SideTag side={order.side} />
                      </td>
                      <td>
                        <OrderStatusPill status={order.status} />
                      </td>
                      <td className="num">{prob(order.prob)}</td>
                      <td className="num muted">{prob(order.prob_lcb)}</td>
                      <td className="num">{cents(order.limit_price)}</td>
                      <td className="num">{shares(order.requested_shares)}</td>
                      <td className="num">{shares(order.filled_shares)}</td>
                      <td className="num">{cents(order.avg_price)}</td>
                      <td className="num">{money(order.notional)}</td>
                      <td className="num muted">{money(order.fee)}</td>
                      <td className="reason" title={order.reason}>
                        {order.reason}
                      </td>
                    </tr>
                    {expanded === order.order_id ? (
                      <tr className="detail-row">
                        <td colSpan={16}>
                          <div className="detail-grid">
                            <div>
                              <span>Reason</span>
                              <p>{order.reason}</p>
                            </div>
                            <div>
                              <span>Event</span>
                              <p className="mono">{order.event_slug}</p>
                            </div>
                            <div>
                              <span>Token</span>
                              <p className="mono">{order.token_id}</p>
                            </div>
                            <div>
                              <span>Exchange order · cycle</span>
                              <p className="mono">
                                {order.exchange_order_id ?? "—"} · #{order.cycle_id ?? "—"}
                              </p>
                            </div>
                          </div>
                          {Object.keys(order.detail).length ? (
                            <pre className="json">{JSON.stringify(order.detail, null, 2)}</pre>
                          ) : null}
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                ))
              ) : (
                <EmptyRow
                  colSpan={16}
                  title="No orders"
                  copy={facets.total ? "No order matches the filters." : "The engine has not sent any orders in this mode yet."}
                />
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}
