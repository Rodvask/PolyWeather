import { useSearchParams } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { OrderAction, OrderFilters, OrderStatus } from "@/api/types";
import { OrdersTable } from "@/components/positions/OrdersTable";
import { Card, ErrorPanel, LoadingPage, PageHead, Segmented, orderStatusLabel } from "@/components/ui";
import { useMode } from "@/lib/mode";
import "@/styles/positions.css";

const ACTIONS: OrderAction[] = ["BUY", "SELL"];
const STATUSES: OrderStatus[] = ["filled", "partial", "unfilled", "rejected", "error"];
const LIMITS = [100, 500, 2000];

export function OrdersPage() {
  const mode = useMode();
  const [params, setParams] = useSearchParams();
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
        sub="Every buy or sell attempt by the engine and the signal behind it, grouped by day. Times in UTC; click a row for details."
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
        <OrdersTable
          orders={orders}
          nowIso={query.data.now}
          limited={orders.length >= limit}
          emptyCopy={facets.total ? "No order matches the filters." : "The engine has not sent any orders in this mode yet."}
          onCity={(city) => setFilter("city", city)}
        />
      </Card>
    </>
  );
}
