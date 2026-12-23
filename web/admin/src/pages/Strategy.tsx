import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { StrategyView } from "@/api/types";
import {
  ConfigHistory,
  DecisionFlow,
  effectiveConfig,
  RuleCard,
  type EffectiveConfig,
  type Rule,
  type Step,
} from "@/components/performance/strategy";
import { SkillKpi } from "@/components/SkillKpi";
import { Card, EmptyRow, ErrorPanel, Kpi, KpiStrip, LoadingPage, PageHead, Pill, Pnl, ScrollTable } from "@/components/ui";
import { dt, money, num, pct, shortDt } from "@/lib/format";
import { useMode } from "@/lib/mode";
import "@/styles/performance.css";

/** Price in cents with up to one decimal: 0.05 -> `5¢`, 0.899 -> `89.9¢`. */
function c(value: number): string {
  return `${Number((value * 100).toFixed(1))}¢`;
}

function p(value: number): string {
  return `${Number((value * 100).toFixed(1))}%`;
}

function minutes(value: number): string {
  return value >= 120 && value % 60 === 0 ? `${value / 60} h` : `${num(value)} min`;
}

function kelly(value: number): string {
  const known: Record<string, string> = { "0.25": "¼", "0.5": "½", "0.33": "⅓", "1": "full" };
  return `${known[String(value)] ?? p(value)} Kelly`;
}

/** Highest price the engine pays for a contract with this lower bound (before tick rounding). */
function entryLimit(lcb: number, cfg: EffectiveConfig): number {
  const target = lcb - cfg.policy.min_edge;
  return target <= 0 ? 0 : target - cfg.policy.fee_rate * target * (1 - target);
}

function steps(cfg: EffectiveConfig): Step[] {
  const weight = cfg.forecast_weight ?? 0;
  return [
    {
      title: "Observe",
      copy: (
        <>
          Read the station's METARs for the local day. The latest report must be at most{" "}
          <b>{minutes(cfg.max_obs_age_min ?? 0)}</b> old, otherwise the event is skipped as stale. No entries from{" "}
          <b>{minutes(cfg.report_guard_min ?? 0)}</b> before the next report is due until it arrives.
        </>
      ),
    },
    {
      title: "Model",
      copy: (
        <>
          Compare with past days within <b>±{cfg.window_days} days</b> of the date at the same time of day (at least{" "}
          <b>{cfg.min_analogs}</b> of them): how much did the high still rise?{" "}
          {weight > 0 ? (
            <>
              On the current local day a recent ensemble forecast, anchored to the latest report, weighs{" "}
              <b>{p(weight)}</b>.{" "}
            </>
          ) : null}
          That gives each bracket a probability <i>p</i> and its 90% lower bound.
        </>
      ),
    },
    ...(cfg.strategy === "consensus" ? consensusSteps(cfg) : edgeSteps(cfg)),
  ];
}

function edgeSteps(cfg: EffectiveConfig): Step[] {
  const pol = cfg.policy;
  return [
    {
      title: "Anchor",
      copy: (
        <>
          Enter only once the day is anchored: at most <b>{p(cfg.max_open_tail ?? 0)}</b> of analog days still rose 3 °F
          (2 °C) or more from here, and the latest report is at least <b>{num(cfg.min_drop ?? 0)}°</b> below the day's
          high. While the temperature is still at its high, the rest of the day depends mostly on weather still to come,
          which the market prices better.
        </>
      ),
      tone: "warn",
    },
    {
      title: "Price",
      copy: (
        <>
          Buy a side with <i>p</i> ≥ <b>{p(pol.min_prob)}</b> only if the ask is at most its lower bound minus{" "}
          <b>{c(pol.min_edge)}</b> and the fee.
        </>
      ),
    },
    {
      title: "Size",
      copy: (
        <>
          Stake <b>{kelly(pol.kelly_fraction)}</b> on the lower bound, capped at <b>{p(pol.max_order_fraction)}</b> per
          order, <b>{p(pol.max_event_fraction)}</b> per event and <b>{p(pol.max_total_fraction)}</b> in total.
        </>
      ),
    },
    {
      title: "Exit",
      copy: (
        <>
          Sell when the bid after fees pays <i>p</i> + <b>{c(pol.exit_margin)}</b> or reaches{" "}
          <b>{c(pol.take_profit)}</b>; otherwise hold to settlement.
        </>
      ),
      tone: "up",
    },
  ];
}

function consensusSteps(cfg: EffectiveConfig): Step[] {
  const pol = cfg.policy;
  const con = cfg.consensus;
  return [
    {
      title: "Follow",
      copy: (
        <>
          Take only a side the market already prices at <b>{p(con.min_market)}</b> or more. The day does not have to be
          anchored, and the model does not have to be ahead of the market.
        </>
      ),
      tone: "warn",
    },
    {
      title: "Confirm",
      copy: (
        <>
          Buy it only if the model's lower bound is at least <b>{p(con.min_model)}</b> and the ask is at most{" "}
          <b>{c(con.max_price)}</b>.
        </>
      ),
    },
    {
      title: "Size",
      copy: (
        <>
          Stake <b>{p(con.stake)}</b> of equity, once per event. If that is below the exchange minimum, buy the minimum
          as long as it fits the <b>{p(pol.max_event_fraction)}</b> event cap.
        </>
      ),
    },
    {
      title: "Exit",
      copy: (
        <>
          Sell when the bid reaches <b>{c(pol.take_profit)}</b>; otherwise hold to settlement.
        </>
      ),
      tone: "up",
    },
  ];
}

type Rules = Record<"entry" | "sizing" | "exits" | "data", Rule[]>;

function rules(cfg: EffectiveConfig, defaults: EffectiveConfig): Rules {
  const pol = cfg.policy;
  const def = defaults.policy;
  const con = cfg.consensus;
  const conDef = defaults.consensus;
  const consensus = cfg.strategy === "consensus";
  const rule = (
    label: string,
    param: string,
    value: number,
    fallback: number,
    show: (value: number) => string,
    copy: Rule["copy"],
  ): Rule => ({ label, param, value: show(value), fallback: show(fallback), differs: value !== fallback, copy });
  return {
    entry: [
      ...(consensus
        ? [
            rule("Market favourite", "consensus.min_market", con.min_market, conDef.min_market, p, <>The market must already give the side at least this probability, read from both order books.</>),
            rule(
              "Model confirmation",
              "consensus.min_model",
              con.min_model,
              conDef.min_model,
              p,
              <>
                The model's <b>90% lower bound</b> for the side must reach this value. It checks that one side only, not
                whether the model agrees with the market on the other brackets.
              </>,
            ),
            rule("Maximum price", "consensus.max_price", con.max_price, conDef.max_price, c, <>Highest ask it pays. Near this price one loss erases many wins.</>),
          ]
        : [
          rule("Minimum probability", "min_prob", pol.min_prob, def.min_prob, p, <>Only near-certain sides are bought: the model must give the side at least this probability of paying.</>),
          rule(
            "Minimum edge",
            "min_edge",
            pol.min_edge,
            def.min_edge,
            c,
            <>
              The price plus the fee must sit this far below the <b>90% lower bound</b> of the probability, not the point
              estimate, so a thin analog sample cannot justify a trade.
            </>,
          ),
          rule(
            "Anchored day",
            "max_open_tail",
            cfg.max_open_tail ?? 0,
            defaults.max_open_tail ?? 0,
            p,
            <>
              Largest share of analog days whose high still rose 3 °F (2 °C) or more after this time of day. Above it the day is
              still open and no new entry is made; exits stay allowed.
            </>,
          ),
          rule(
            "High turned",
            "min_drop",
            cfg.min_drop ?? 0,
            defaults.min_drop ?? 0,
            (value) => `${num(value)}°`,
            <>
              No entry until the latest routine report is this many degrees (settlement unit) below the day's high. Entries
              made at the high lost most of the paper bankroll; 0 disables the rule.
            </>,
          ),
          rule(
            "Model ahead of market",
            "skill_min_n",
            cfg.skill_min_n ?? 0,
            defaults.skill_min_n ?? 0,
            (value) => (value ? `${num(value)} predictions` : "off"),
            <>
              Every entry bets the model against the price, so it only pays if the model forecasts better. Each half hour the
              engine records both probabilities for in-play brackets; entries need a lower log loss than the market over at
              least this many resolved predictions of tradable states (and 20 events) in the last{" "}
              <b>{cfg.skill_days ?? 0} days</b>. 0 disables the rule.
            </>,
          ),
          ]),
      rule(
        "Taker fee",
        "fee_rate",
        pol.fee_rate,
        def.fee_rate,
        p,
        <>
          Fee per share is rate × price × (1 − price); every gate and size is computed after it.
        </>,
      ),
    ],
    sizing: [
      ...(consensus
        ? [
            rule("Stake", "consensus.stake", con.stake, conDef.stake, p, <>Share of equity per entry. A small account buys the exchange minimum instead when the event cap has room, so the real stake can be larger.</>),
          rule("Per event", "max_event_fraction", pol.max_event_fraction, def.max_event_fraction, p, <>Largest cost basis in one city and day, all brackets together.</>),
            rule("Total", "consensus.max_exposure", con.max_exposure, conDef.max_exposure, p, <>Largest cost basis across all open positions.</>),
          ]
        : [
          rule("Kelly fraction", "kelly_fraction", pol.kelly_fraction, def.kelly_fraction, kelly, <>Share of the full Kelly stake computed on the lower bound and the all-in price.</>),
          rule("Per order", "max_order_fraction", pol.max_order_fraction, def.max_order_fraction, p, <>Largest single buy as a share of equity.</>),
          rule("Per event", "max_event_fraction", pol.max_event_fraction, def.max_event_fraction, p, <>Largest cost basis in one city and day, all brackets together.</>),
          rule("Total", "max_total_fraction", pol.max_total_fraction, def.max_total_fraction, p, <>Largest cost basis across all open positions.</>),
          ]),
      rule(
        "Daily loss limit",
        "daily_loss_limit",
        cfg.daily_loss_limit ?? 0,
        defaults.daily_loss_limit ?? 0,
        p,
        <>When equity falls this far below its value at UTC midnight, new entries pause until the next UTC day.</>,
      ),
      rule("Minimum order", "min_notional", pol.min_notional, def.min_notional, money, <>Smaller fills are not worth placing.</>),
    ],
    exits: [
      ...(consensus
        ? []
        : [
          rule(
            "Fair-value margin",
            "exit_margin",
            pol.exit_margin,
            def.exit_margin,
            c,
            <>
              Sell as soon as the bid, after the fee, pays at least <i>p</i> plus this margin: holding is then worth less
              than selling, and the capital is recycled.
            </>,
          ),
          rule(
            "Rebuy cooldown",
            "rebuy_cooldown_min",
            cfg.rebuy_cooldown_min ?? 0,
            defaults.rebuy_cooldown_min ?? 0,
            minutes,
            <>A contract just sold is not bought back for this long. Adding to an event also needs a newer observation.</>,
          ),
          ]),
      rule("Take profit", "take_profit", pol.take_profit, def.take_profit, c, <>Sell whatever the bid at or above this price absorbs, even if the model is more confident.</>),
    ],
    data: [
      rule("Observation age", "max_obs_age_min", cfg.max_obs_age_min ?? 0, defaults.max_obs_age_min ?? 0, minutes, <>Older latest METAR: the event is marked stale and not priced.</>),
      rule("Report guard", "report_guard_min", cfg.report_guard_min ?? 0, defaults.report_guard_min ?? 0, minutes, <>No entries from this long before the next routine report is due until it is published: faster feeds already show it to the market.</>),
      rule("Analog window", "window_days", cfg.window_days ?? 0, defaults.window_days ?? 0, (value) => `±${value} days`, <>Past days count as analogs when within this many calendar days of the target date, in any year.</>),
      rule("Minimum analogs", "min_analogs", cfg.min_analogs ?? 0, defaults.min_analogs ?? 0, (value) => `${value} days`, <>Fewer complete analog days: the event is not priced at all.</>),
      rule("Forecast weight", "forecast_weight", cfg.forecast_weight ?? 0, defaults.forecast_weight ?? 0, (value) => (value ? p(value) : "off"), <>Share of the ensemble forecast in the current day's probabilities; the analog days carry the rest.</>),
      rule("Forecast age", "forecast_max_age_min", cfg.forecast_max_age_min ?? 0, defaults.forecast_max_age_min ?? 0, minutes, <>With no forecast this recent, the event is priced from analog days alone.</>),
      rule("Cycle interval", "interval_s", cfg.interval_s ?? 0, defaults.interval_s ?? 0, (value) => `${num(value)} s`, <>Time between engine cycles; each cycle prices every event, then trades.</>),
    ],
  };
}

function Stations({ data, cfg }: { data: StrategyView; cfg: EffectiveConfig }) {
  const allowed = cfg.stations ? new Set(cfg.stations) : null;
  return (
    <Card
      title="Stations"
      sub={
        allowed
          ? `Restricted to ${cfg.stations?.join(", ")}. Events seen in the last ${data.station_days} days.`
          : `Every catalog station that settles on routine METARs. Events seen in the last ${data.station_days} days.`
      }
      flush
    >
      <ScrollTable short>
        <table className="data compact">
          <thead>
            <tr>
              <th>Station</th>
              <th>City</th>
              <th>Unit</th>
              <th className="num" title="Events (city × day) the engine tracked">
                Events
              </th>
              <th className="num" title="Events with a model price right now (status ok)">
                Priced
              </th>
              <th>Traded</th>
            </tr>
          </thead>
          <tbody>
            {data.stations.length ? (
              data.stations.map((station) => (
                <tr key={station.icao}>
                  <td className="mono strong">{station.icao}</td>
                  <td>{station.cities}</td>
                  <td className="mono muted">°{station.unit}</td>
                  <td className="num">{station.events}</td>
                  <td className="num">{station.priced}</td>
                  <td>
                    {!allowed || allowed.has(station.icao) ? <Pill tone="ok">Yes</Pill> : <Pill tone="neutral">Excluded</Pill>}
                  </td>
                </tr>
              ))
            ) : (
              <EmptyRow colSpan={6} title="No events tracked recently" />
            )}
          </tbody>
        </table>
      </ScrollTable>
    </Card>
  );
}

function ConsensusBrakeCard({ brake }: { brake: NonNullable<StrategyView["consensus_brake"]> }) {
  return (
    <Card
      title="Consensus brake"
      sub={
        brake.active
          ? "New consensus entries are paused until the review reset moves past the losses."
          : "Consensus entries are allowed while recent losses and drawdown stay under the limits."
      }
    >
      <div className={`brake-panel ${brake.active ? "warning" : "ok"}`}>
        <div className="brake-head">
          <Pill tone={brake.active ? "warning" : "ok"}>{brake.active ? "Entries paused" : "Entries allowed"}</Pill>
          <span>
            {brake.reason ??
              `${brake.max_losses} losses in the last ${brake.recent} finished consensus positions, or ${p(brake.drawdown)} drawdown, pauses entries.`}
          </span>
        </div>
        <p className="brake-meta">
          Counting positions closed after <b>{brake.reset_at ? `${dt(brake.reset_at)} UTC` : "the beginning"}</b> ·{" "}
          {brake.considered} of the last {brake.recent} positions reviewed · {brake.total_results} finished since reset.
        </p>
        {brake.losses.length ? (
          <ul className="brake-losses">
            {brake.losses.map((loss) => (
              <li key={`${loss.closed_at}-${loss.city}-${loss.bracket_label}-${loss.side}`}>
                <span className="mono muted">{shortDt(loss.closed_at)}</span>
                <span>
                  {loss.city} {loss.bracket_label} {loss.side}
                </span>
                <Pnl value={loss.pnl} />
              </li>
            ))}
          </ul>
        ) : (
          <p className="brake-meta">No losses among the reviewed positions.</p>
        )}
        {brake.active ? (
          <p className="brake-command">
            After reviewing the losses, run <code>make reset-consensus</code> (or move{" "}
            <code>ENGINE_CONSENSUS_RESET_AT</code> in <code>.env</code> past them) and restart the engine.
          </p>
        ) : null}
      </div>
    </Card>
  );
}

export function StrategyPage() {
  const mode = useMode();
  const query = useQuery({
    queryKey: queryKeys.strategy(mode),
    queryFn: () => api.strategy(mode),
    refetchInterval: 60_000,
  });
  if (query.isPending) return <LoadingPage cards={3} />;
  if (query.isError) return <ErrorPanel message={query.error.message} onRetry={() => void query.refetch()} />;
  const data = query.data;
  const defaults = effectiveConfig(null, data.defaults);
  const cfg = effectiveConfig(data.config, data.defaults);
  const pol = cfg.policy;
  const con = cfg.consensus;
  const consensus = cfg.strategy === "consensus";
  const bankroll = data.account?.bankroll ?? cfg.bankroll ?? null;
  const groups = rules(cfg, defaults);
  const example = entryLimit(0.95, cfg);

  return (
    <>
      <PageHead
        title="Strategy"
        sub={`How the ${consensus ? "consensus" : "edge"} strategy picks, sizes and exits trades, with the numbers of the latest finished ${mode} cycle.`}
        right={
          data.config ? (
            <span className="muted">
              Config of cycle <span className="mono">#{data.config_cycle_id}</span> · {dt(data.config_at)} UTC
            </span>
          ) : (
            <Pill tone="warning" title="No finished cycle in this mode: showing the engine defaults">
              Engine defaults
            </Pill>
          )
        }
      />
      <KpiStrip>
        <Kpi label="Bankroll" value={money(bankroll)} sub={data.account ? `since ${dt(data.account.started_at)}` : "no account yet"} />
        {consensus ? (
          <>
            <Kpi label="Min market" value={p(con.min_market)} sub="side's market price" />
            <Kpi label="Min model" value={p(con.min_model)} sub="90% lower bound" />
            <Kpi label="Max price" value={c(con.max_price)} sub="highest ask paid" />
            <Kpi label="Sizing" value={p(con.stake)} sub={`≤ ${p(con.max_exposure)} in total`} />
          </>
        ) : (
          <>
            <Kpi label="Min probability" value={p(pol.min_prob)} sub="side's model p" />
            <Kpi label="Min edge" value={c(pol.min_edge)} sub="vs 90% lower bound" />
            <Kpi label="Sizing" value={kelly(pol.kelly_fraction)} sub={`≤ ${p(pol.max_order_fraction)} per order`} />
            <Kpi label="Anchored day" value={`≤ ${p(cfg.max_open_tail ?? 0)}`} sub="open tail to enter" />
          </>
        )}
        <Kpi label="Daily loss limit" value={pct(cfg.daily_loss_limit, 0)} sub="pauses entries" />
        <Kpi
          label="Notifications"
          value={cfg.notifications ? "On" : "Off"}
          tone={cfg.notifications ? "up" : ""}
          sub={cfg.notifications ? "trades and limits are sent" : "nothing is sent"}
        />
        <SkillKpi skill={data.skill} gates={!consensus} />
      </KpiStrip>

      {data.consensus_brake ? <ConsensusBrakeCard brake={data.consensus_brake} /> : null}

      <Card
        title="How a decision is made"
        sub={
          consensus
            ? "Every cycle, for each city and day: exits for held contracts first, then at most one entry per event, the side whose lower bound most exceeds its cost."
            : "Every cycle, for each city and day: exits for held contracts first, then at most one entry, the candidate with the best return per dollar."
        }
      >
        <DecisionFlow steps={steps(cfg)} />
      </Card>

      <div className="rule-grid section-gap">
        <div className="rule-column">
          <RuleCard
            title="Entry gates"
            sub="All must hold for a buy"
            rules={groups.entry}
            footer={
              consensus ? (
                "One entry per event: once it has bought, it never adds to that city and day."
              ) : (
                <>
                  Example: a side whose lower bound is 95% is bought at up to <b>≈ {c(example)}</b> (before tick
                  rounding). A bracket held on one side is never bought on the other.
                </>
              )
            }
          />
          <RuleCard title="Exits" sub="Checked every cycle for each held contract" rules={groups.exits} />
        </div>
        <div className="rule-column">
          <RuleCard title="Sizing" sub={consensus ? "A fixed stake within the caps and the cash on hand" : "The smallest of the Kelly stake, the caps and the cash on hand"} rules={groups.sizing} />
          <RuleCard title="Data rules" sub="When an event can be priced at all" rules={groups.data} />
        </div>
      </div>

      <div className="grid grid-2 section-gap">
        <Stations data={data} cfg={cfg} />
        <ConfigHistory history={data.history} />
      </div>

      {data.config ? (
        <details className="raw-config section-gap">
          <summary>Recorded configuration (JSON)</summary>
          <pre className="json">{JSON.stringify(data.config, null, 2)}</pre>
        </details>
      ) : null}
    </>
  );
}
