# Model Card — PolyWeather

**Status:** phase 2, primary model locked for forward; **G2 not approved**.
**Lock data cutoff:** 2026-11-09.
**Holdout start:** 2026-11-10.
**Last update:** 2026-11-11.

## 1. Purpose and scope

The model estimates the distribution of the daily temperature settlement for the
five US stations of the shortlist, in discrete 2 °F brackets:

| City | Station | Time zone |
|---|---|---|
| Los Angeles | KLAX | America/Los_Angeles |
| Houston | KHOU | America/Chicago |
| Denver | KDEN | America/Denver |
| Seattle | KSEA | America/Los_Angeles |
| Miami | KMIA | America/New_York |

The settlement is taken from the last available `settlement_label`, preferring
NWS CLI and using METAR IEM as fallback. The model **does not** decide execution,
sizing or risk; those layers live in `src/polyweather/execution/` and receive an
already constructed distribution.

It does not cover, yet:

- `lowest` markets in production;
- international stations or HKO;
- Polymarket US;
- negRisk arbitrage;
- market making or automatic redemption.

## 2. Versions and contract

The manifest `docs/forward-lock.json` freezes versions and SHA-256. The
pre-registered primary is:

| Role | Version | Family | Artifact |
|---|---|---|---|
| Primary | `nowcast-gfs-15h-2026-11-09` | `metar_nowcast_empirical_residual` | lock `docs/forward-lock.json` |
| Secondary | `ensemble-equal-weight-refresh-2026-11-09-lead1/2/3` | equal-weight ensemble | lock |
| Secondary | `ensemble-equal-weight-2026-11-09[-lead2]` | equal-weight ensemble | lock |
| Secondary | `residual-baseline-2026-11-09[-lead2]` | empirical baseline | lock |

Evaluation rules:

- target `>= 2026-11-10`;
- `as_of <= 15:00 local station time + 15 min`;
- one snapshot per `(model_version, target, lead, station)` — the most recent;
- `--all-runs` and `--no-decision-cutoff` are audit only;
- the version and the cutoff are not chosen by looking at the outcome.

## 3. Features and construction

### Residual baseline

- Deterministic forecast from the numerical model (GFS, ECMWF or ICON).
- Empirical residuals `observed - forecast` computed only with labels prior to
  the target.
- Bracket distribution from the residual sample, with a configurable minimum
  number of samples (`60` by default).
- No market features in the probability.

### Equal-weight ensemble

- GFS + ECMWF + ICON components over a common ladder.
- Equal-weight average of probabilities; it is not weighted by historical
  performance to avoid overfitting with the available sample.
- `refresh` variant built with the most recent data cutoff.

### Intraday nowcast (primary)

- METAR observations of the target day up to the cutoff.
- Observed maximum and GFS empirical residual for the rest of the day.
- The bracket probability is recomputed with the empirical distribution.
- It does not use the market price as input.
- The operational cutoff is 15:00 local. The scheduler (`nowcast_intraday.py`)
  scans a window of `[cutoff, cutoff + 6 h)` with a timer every 10 min, but
  **it only persists if `as_of <= cutoff + 15 min`**. A later tick does not
  create a late primary run: if no eligible one exists, it records health
  `degraded` and exits with an error. The scorer applies the same 15 min grace;
  older runs that already exist outside it are kept, but do not count. The
  heartbeat with no stations due preserves `degraded`/`error`; only a cycle with
  an eligible run returns to `ok`. The fail-closed audit detects missing
  eligible coverage of either of the two statistics.

No path trains with the label of the day it predicts. Features with a future
timestamp are blocked by the PIT cutoffs of storage.

## 4. Available validation

### Benchmark of closed events

2026-10-04 → 2026-11-08, 161 highest events with aligned settlement (19
Denver KBKF excluded), cutoff 15:00:

| Metric | Nowcast | Market |
|---|---:|---:|
| Brier | **0.2061** | 0.2598 |
| Log loss | 0.4751 | **0.4652** |
| Top-1 | **85.1 %** | 78.3 % |

There is no uniform edge: the nowcast wins Brier/top-1 and loses log loss; KDEN
helps and KHOU loses. At 18:00 the market wins Brier and log loss.

### G2 (window 2026-10-04 → 2026-11-08)

| Criterion | Result | Status |
|---|---|---|
| RPS nowcast vs market | 0.1410 vs 0.1455 | Passes by margin |
| Brier nowcast vs market | 0.2023 vs 0.2604 | Passes |
| Log loss nowcast vs market | 0.4707 vs 0.4677 | Does not pass |
| ECE nowcast | 0.0205 (limit 0.02) | At the limit |
| Calibration slope | 1.443 (range 0.85–1.15) | **Does not pass** |
| CRPS vs raw ensemble | Not measured | Pending |
| Forward L2 | Not measured | Pending |

**Conclusion:** G2 **not approved**. The result is diagnostic, not an
authorization to trade. The favorable Brier must not be presented as an economic
edge.

### Forward

Targets from 2026-11-10 onward are reserved. As of 2026-11-11 there are no
settled forward labels; any holdout metric would be premature. The scorer
`scripts/evaluate_predictions.py --forward-lock ... --json` and the audit
`scripts/audit_forward_predictions.py` are ready, but no score is reported until
labels exist.

## 5. Known limitations

1. **No historical L2:** the fill model was only validated on recent snapshots
   and on 3 shadow decisions; there is no executable multi-day backtest.
2. **Small sample:** 159–161 events, one season and five stations.
3. **Denver KBKF:** 19 early events use another station and are left out.
4. **No `lowest`:** the sample is insufficient and the market is better in the
   limited benchmark.
5. **Calibration:** the nowcast is underconfident (slope > 1); the ensemble
   isotonic is not adopted in production.
6. **Real fee:** the taker formula is validated offline, but not against a real
   fill; the weather fee in Gamma comes back empty.
7. **Latency:** pure inference is < 1 ms, but the end-to-end path (DB, network,
   process, execution) was not measured.
8. **Difficult market:** external evidence and the benchmark show that beating
   the price is not demonstrated.

## 6. Operational and change contract

- The artifact is registered in `model_versions` with SHA-256; the lock is
  verified before scoring.
- A change of model, features or cutoff invalidates the forward comparison; it
  must be registered as a new version and must not replace the lock after
  observing outcomes.
- Promotion uses `scripts/promote_model.py` with explicit gates and initial
  human approval; the champion is consumed by family/lead.
- The first real promotion requires forward labels, not only historical
  metrics.
- Any edge conclusion requires fees, spread, depth, latency and settled PnL; RPS
  is not enough.

## 7. Reproduction

```bash
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08
.venv/bin/python scripts/evaluate_predictions.py \
  --start 2026-11-10 --forward-only --forward-lock docs/forward-lock.json \
  --aggregate --json
.venv/bin/python scripts/audit_forward_predictions.py
.venv/bin/python scripts/forward_coverage.py --end 2026-11-12
```

The benchmark uses normalized last-trade prices and does not include costs; its
numbers are not PnL.
