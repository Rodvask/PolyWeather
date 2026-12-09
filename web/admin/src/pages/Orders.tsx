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
    refetchInterval: 30_000,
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
        title="Operaciones"
        sub="Cada intento de compra o venta del motor, con su motivo. Horas en UTC."
        right={<span className="muted">{facets.total} órdenes en total</span>}
      />
      <div className="filters toolbar">
        <select
          className="input"
          value={filters.city ?? ""}
          onChange={(event) => setFilter("city", event.target.value || undefined)}
          aria-label="Ciudad"
        >
          <option value="">Todas las ciudades</option>
          {Object.entries(facets.cities).map(([city, count]) => (
            <option key={city} value={city}>
              {city} ({count})
            </option>
          ))}
        </select>
        <Segmented
          label="Acción"
          value={action ?? "all"}
          onChange={(value) => setFilter("action", value === "all" ? undefined : value)}
          options={[
            { value: "all", label: "Todas" },
            { value: "BUY", label: `Compras (${facets.actions.BUY ?? 0})` },
            { value: "SELL", label: `Ventas (${facets.actions.SELL ?? 0})` },
          ]}
        />
        <select
          className="input"
          value={status ?? ""}
          onChange={(event) => setFilter("status", event.target.value || undefined)}
          aria-label="Estado"
        >
          <option value="">Todos los estados</option>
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
          aria-label="Límite"
        >
          {LIMITS.map((value) => (
            <option key={value} value={value}>
              Últimas {value}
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
            Limpiar filtros
          </button>
        ) : null}
      </div>
      <Card flush>
        <div className="table-wrap table-scroll tall">
          <table className="data">
            <thead>
              <tr>
                <th>Hora</th>
                <th>Ciudad</th>
                <th>Fecha</th>
                <th>Rango</th>
                <th>Acción</th>
                <th>Lado</th>
                <th>Estado</th>
                <th className="num">p</th>
                <th className="num">lcb</th>
                <th className="num">Límite</th>
                <th className="num">Pedidas</th>
                <th className="num">Ejecutadas</th>
                <th className="num">Precio</th>
                <th className="num">Nocional</th>
                <th className="num">Fee</th>
                <th>Motivo</th>
              </tr>
            </thead>
            <tbody>
              {orders.length ? (
                orders.map((order) => (
                  <Fragment key={order.order_id}>
                    <tr
                      className={`clickable ${expanded === order.order_id ? "expanded" : ""}`}
                      onClick={() => setExpanded(expanded === order.order_id ? null : order.order_id)}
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
                              <span>Motivo</span>
                              <p>{order.reason}</p>
                            </div>
                            <div>
                              <span>Evento</span>
                              <p className="mono">{order.event_slug}</p>
                            </div>
                            <div>
                              <span>Token</span>
                              <p className="mono">{order.token_id}</p>
                            </div>
                            <div>
                              <span>Orden exchange · ciclo</span>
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
                  title="Sin órdenes"
                  copy={facets.total ? "Ninguna orden coincide con los filtros." : "El motor aún no ha enviado órdenes en este modo."}
                />
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}
