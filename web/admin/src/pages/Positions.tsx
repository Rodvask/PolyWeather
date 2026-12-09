import { useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { EngineEvent, Position } from "@/api/types";
import { HistoryTable } from "@/components/positions/HistoryTable";
import { heldContext, isAtRisk } from "@/components/positions/model";
import { OpenPositionCard } from "@/components/positions/OpenPositionCard";
import { PositionsKpis, RiskBanner } from "@/components/positions/RiskReward";
import { Card, Empty, ErrorPanel, LoadingPage, PageHead } from "@/components/ui";
import { useNow } from "@/lib/live";
import { useMode } from "@/lib/mode";
import "@/styles/positions.css";

function matches(position: Position, needle: string): boolean {
  return !needle || `${position.city} ${position.bracket_label} ${position.event_slug}`.toLowerCase().includes(needle);
}

export function PositionsPage() {
  const mode = useMode();
  const query = useQuery({
    queryKey: queryKeys.positions(mode),
    queryFn: () => api.positions(mode),
  });
  // Engine state (model p, temperatures) and station clocks for the open cards; the cards render without them.
  const events = useQuery({ queryKey: queryKeys.events(mode), queryFn: () => api.events(mode) });
  const today = useQuery({ queryKey: queryKeys.today, queryFn: api.today });
  const now = useNow(15_000);
  const [params, setParams] = useSearchParams();
  const search = params.get("q") ?? "";
  const needle = search.trim().toLowerCase();

  const byEvent = useMemo(
    () => new Map<string, EngineEvent>((events.data?.events ?? []).map((event) => [event.event_id, event])),
    [events.data],
  );
  const open = useMemo(
    () =>
      // At-risk positions first; the API order (date, city, bracket) otherwise.
      (query.data?.open ?? [])
        .filter((row) => matches(row, needle))
        .sort((a, b) => Number(isAtRisk(b)) - Number(isAtRisk(a))),
    [query.data, needle],
  );
  const history = useMemo(
    () => (query.data?.history ?? []).filter((row) => matches(row, needle)),
    [query.data, needle],
  );

  if (query.isPending) return <LoadingPage cards={2} />;
  if (query.isError) return <ErrorPanel message={query.error.message} onRetry={() => void query.refetch()} />;
  const atRisk = query.data.open.filter(isAtRisk).length;

  return (
    <>
      <PageHead
        title="Positions"
        sub="Open positions marked to the best bid, and what closed positions won or lost."
        right={
          <input
            className="input"
            type="search"
            placeholder="Filter city or bracket"
            aria-label="Filter city or bracket"
            value={search}
            onChange={(event) =>
              setParams(
                (current) => {
                  const next = new URLSearchParams(current);
                  if (event.target.value) next.set("q", event.target.value);
                  else next.delete("q");
                  return next;
                },
                { replace: true },
              )
            }
          />
        }
      />
      <PositionsKpis data={query.data} atRisk={atRisk} />
      <RiskBanner data={query.data} />

      <div className="section-bar">
        <div className="section-title">
          <h2>Open</h2>
          <span className="muted">
            {open.length} {open.length === 1 ? "position" : "positions"}
            {needle && open.length !== query.data.open.length ? ` of ${query.data.open.length}` : ""}
          </span>
        </div>
        {open.length ? (
          <div className="pos-legend muted">
            <span>
              <i className="key entry" /> entry
            </span>
            <span>
              <i className="key bid" /> bid
            </span>
            <span>
              <i className="key model" /> model p (held side)
            </span>
            <span>
              <i className="key risk" /> below half the entry
            </span>
          </div>
        ) : null}
      </div>
      {open.length ? (
        <div className="pos-grid">
          {open.map((row) => (
            <OpenPositionCard
              key={row.token_id}
              position={row}
              context={heldContext(row, byEvent)}
              extra={today.data?.events[row.event_id]}
              now={now}
            />
          ))}
        </div>
      ) : (
        <Card>
          <Empty
            title="No open positions"
            copy={query.data.open.length ? "No open position matches the filter." : "The engine holds nothing right now."}
          />
        </Card>
      )}

      <Card
        title="History"
        sub={`${history.length} closed or settled${query.data.totals.closed_count > query.data.history.length ? ` (latest ${query.data.history.length})` : ""} · grouped by close day (UTC)`}
        flush
        className="section-gap"
      >
        <HistoryTable rows={history} nowIso={query.data.now} />
      </Card>
    </>
  );
}
