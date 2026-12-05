# Model Card — PolyWeather

**Status:** phase 2, primary model locked for forward; **G2 not approved**.
**Lock data cutoff:** 2026-11-09.
**Holdout start:** 2026-11-10.
**Last update:** 2026-12-01.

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
already constructed distribution. Section 6 describes what the decision layer
does with those probabilities.

It does not cover, yet:

- `lowest` markets in production;
- international stations or HKO;
- Polymarket US;
- negRisk arbitrage;
- market making or automatic redemption.

## 2. Versions and contract

The active manifest `docs/forward-lock-2026-12-06.json` freezes versions and
SHA-256. Epoch 3 (start 2026-12-06) freezes the 2026-12-04 daily artifacts; epoch 2
(`docs/forward-lock-2026-11-14.json`) closed after the 2026-12-01 database loss
and epoch 1 (`docs/forward-lock.json`) is closed. The pre-registered primary is:

| Role | Version | Family | Artifact |
|---|---|---|---|
| Primary | `nowcast-15-2026-12-04-gfs_seamless-lead1` | `metar_nowcast_empirical_residual` | `docs/forward-lock-2026-12-06.json` |
| Secondary | `ensemble-equal-weight-refresh-2026-12-04-lead1/2` | equal-weight ensemble | lock |

Evaluation rules:

- target `>= 2026-11-14`;
- `as_of <= 15:00 local station time + 15 min`;
- one snapshot per `(model_version, target, lead, station)` — the most recent;
- `--all-runs` and `--no-decision-cutoff` are audit only;
- the version and the cutoff are not chosen by looking at the outcome.

## 3. Features and construction

### Persistence baseline

- Forecast for local day `D` is the METAR-derived observed extreme from
  `D-1`; the row is stored as `model='persistence'`, `lead_days=1`.
- Labels use the same `source='metar_routine'` / `input_source='iem_asos'`
  selection and latest-revision ordering as `training_samples`.
- Residual distribution is fitted with the same station/statistic/month
  grouping as the other baselines.
- It assumes the prior-day label is available at local midnight; official
  CLI settlement can occur later. It is a reference baseline, not a
  production model.

### Residual baseline

- Deterministic forecast from the numerical model (GFS, ECMWF or ICON).
- Empirical residuals `observed - forecast` computed only with labels prior to
  the target.
- Bracket distribution from the residual sample, with a configurable minimum
  number of samples (`60` by default).
- No market features in the probability.

### Student-t residual with EWMA bias

- `observed = forecast + bias + scale · T(df)` on the deterministic forecast,
  with `df=5` by default.
- `bias` is an EWMA state with a 180-day half-life by default; `scale` uses
  every prior residual in the group without recency weighting. Groups are
  month-specific with a pooled fallback and require at least 60 samples.
- The fit receives the target date as `as_of`, so samples on or after the
  target are excluded. It does not use market prices.
- EMOS is not implemented: the historical ensemble archive is only
  2026-11-10→13, so there is no walk-forward sample to fit it.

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

### Post-hoc robustness: expanded 270-event sample with KBKF (nested, not independent)

The original 161-event benchmark above remains the G2 headline. This expansion
is nested and post-hoc, not independent validation. The September backfill
(95 events, 290,525 price points) was retained only after the settlement audit;
KBKF was then registered and backfilled (26,888 METAR reports, 2,050 labels,
40,876 forecast rows); its `resolutionSource` is Weather Underground, but its
METAR labels matched all 38 KBKF market winners, and all 38 KBKF event dates
have labels. The clean window now has **275/275 checked winner matches**,
**0 station mismatches**, **270 eligible nowcast events** (38 KBKF baseline; 37
pass the nowcast filter; 5 skipped: 4 stale and 1 without a 15:00 market ladder,
KBKF 2026-09-17). Market prices are normalized last trades, so this is still
not an executable comparison.

| Metric | Nowcast | Market |
|---|---:|---:|
| Brier | **0.2349** | 0.2902 |
| Log loss | 0.5223 | **0.5194** |
| Top-1 | **85.2 %** | 77.4 % |
| RPS | **0.1514** | 0.1602 |
| ECE | 0.0185 | **0.0104** |

The calibration slope is **1.4065**, outside `[0.85, 1.15]`; pooled log loss
also loses. The market-entropy split (terciles `q1=0.3372`, `q2=0.8405`;
date-cluster bootstrap) confirms the concentration:

| Regime | n | Nowcast Brier / log loss / RPS | Market Brier / log loss / RPS | Brier Δ 95 % CI |
|---|---:|---|---|---|
| High | 89 | **0.4342** / 0.8803 / **0.2750** | 0.5055 / **0.8869** / 0.2803 | [−0.1581, +0.0199] |
| Mid | 90 | **0.2348** / **0.5166** / **0.1491** | 0.3485 / 0.6142 / 0.1922 | [−0.2108, −0.0227] |
| Low | 91 | 0.0402 / 0.1779 / 0.0327 | **0.0221** / **0.0661** / **0.0112** | [−0.0065, +0.0353] |

Only the mid regime has a Brier interval excluding zero; high and low do not.
In particular, low's 157-event interval `[+0.0192,+0.0275]` is not stable: the
270-event low interval `[−0.0065,+0.0353]` includes zero.

The pooled result is **not uniformly station-robust**. KBKF `n=37` now supports
the nowcast (Brier 0.3302 vs 0.4414; log loss 0.6767 vs 0.7948), as do KDEN
`n=17` (0.2103 vs 0.4592; 0.5580 vs 0.7989) and KMIA `n=55` (0.1140 vs 0.2187;
0.3451 vs 0.4100). KLAX `n=54` loses log loss badly (0.2136 vs 0.1057; Brier
0.0493 vs 0.0485), KSEA `n=54` loses log loss (0.9667 vs 0.8783; Brier 0.4968
vs 0.5102), and KHOU `n=53` is mixed (Brier 0.2241 vs 0.2270; log loss 0.4488
vs 0.4066). The mid-regime result is pooled and must not be read as a
per-station edge.

The August extension (225 events, 583,752 points) remains **rejected**: 14/439
winner mismatches are independent of the station registry, so it is not used.
This larger clean sample strengthens the mid-regime diagnostic but does not
promote the model.

### Temperature scaling diagnostic (post-hoc, not promotion)

A single ladder temperature divides the logits before the softmax; it is fitted
only on strictly prior events (minimum 30, grid 0.40–2.00, log-loss objective)
and applied walk-forward. On the 270-event post-hoc sample it selects 0.70/0.75
for 236 events and 1.00 for 34 (initial history):

| Policy | Brier | Log loss | RPS | ECE | Slope | Top-1 |
|---|---:|---:|---:|---:|---:|---:|
| Nowcast | 0.2349 | 0.5223 | 0.1514 | 0.0185 | 1.4065 | 85.2 % |
| Temperature, walk-forward | **0.2277** | **0.4741** | **0.1426** | **0.0056** | **1.0115** | 85.2 % |
| Temperature, in-sample T=0.75 | 0.2260 | 0.4656 | 0.1414 | 0.0038 | 1.0019 | 85.2 % |
| Market | 0.2902 | 0.5194 | 0.1602 | 0.0104 | — | 77.4 % |

The walk-forward result beats the market on log loss, RPS and ECE, and its
slope enters the 0.85–1.15 gate. A paired date-cluster bootstrap (2,000
resamples, temperature vs base) gives Brier delta **[-0.0154,+0.0010]**
(includes zero), log loss **[-0.0763,-0.0176]**, and RPS
**[-0.0150,-0.0020]**. The gain is therefore significant on log loss and RPS,
but not on Brier.

It is **not a promotion claim** and not station-uniform. KSEA worsens on every
point metric (Brier 0.5152 vs 0.4968; log loss 0.9931 vs 0.9667; ECE 0.0248 vs
0.0185; slope 0.791 vs 1.106). KLAX RPS and KHOU log-loss/RPS confidence
intervals exclude zero; the other station intervals include zero. By
market-entropy regime, the high tercile (n=89) worsens point estimates (Brier
0.4458 vs 0.4342) while low/mid improve; the early date half improves
Brier/log loss/RPS with intervals excluding zero, but the late half intervals
include zero. Per-station T was tested and is worse pooled (Brier 0.2390, log
loss 0.5129), so it is not adopted. The sample is post-hoc, the grid/objective
were inspected on 2026, and forward A/B validation is required before adopting
global temperature scaling.

### Deterministic lead-1 baseline (same 161 events, cutoff 06:00)

| Metric | Persistence | GFS emp | GFS t | NBM emp | NBM t | Market |
|---|---:|---:|---:|---:|---:|---:|
| Brier | 0.8778 | 0.7783 | 0.7670 | 0.7068 | 0.7244 | **0.5549** |
| Log loss | 2.1405 | 1.7392 | 1.7005 | 1.5617 | 1.5953 | **1.0598** |
| Top-1 | 19.3 % | 33.5 % | 34.8 % | 42.2 % | 36.7 % | **57.8 %** |
| RPS | 1.0489 | 0.7106 | 0.7206 | 0.6348 | 0.6656 | **0.3654** |

Persistence uses yesterday's METAR label as today's forecast (10,440 derived
rows, 2024-01-02→2026-11-10) and assumes it is available at local midnight;
official CLI settlement can be later. It is the weakest baseline. NBM
previous-run lead1 was backfilled for 5 stations from 2024-10-08 (7,630 rows)
and improves the deterministic baseline, but **does not beat the market**.
Student-t uses df 5, a 180-day EWMA bias state, an unweighted scale over all
prior residuals, and min 60 samples. On the full sample, GFS t improves
Brier/log loss/top-1/ECE versus GFS empirical, and both slopes pass, but
loses RPS; NBM t improves only ECE/slope and loses Brier/log loss/top-1/RPS.
The configuration was selected on the first half (2026-10-04→10-20, 68
events) by log loss under a 0.85–1.15 slope gate; GFS `df=5, halflife=90`
was rejected with a first-half slope of 1.1611. The second half
(2026-10-21→11-08, 93 events) is the **only blind result**:

| Model | Brier | Log loss | Top-1 | RPS | ECE | Slope |
|---|---:|---:|---:|---:|---:|---:|
| GFS empirical | 0.7899 | 1.7985 | 32.3% | 0.7410 | 0.0183 | 0.9989 |
| GFS Student-t | **0.7855** | **1.7883** | **35.5%** | 0.7671 | **0.0129** | 0.8344 |
| NBM empirical | **0.7053** | **1.5568** | **45.2%** | **0.6230** | 0.0296 | 1.3468 |
| NBM Student-t | 0.7393 | 1.6417 | 33.3% | 0.6616 | **0.0125** | **1.1291** |
| Market | **0.5415** | **1.0563** | **59.1%** | **0.3692** | 0.0174 | — |

GFS t vs GFS empirical: ΔBrier **−0.0044**, Δlog loss **−0.0102**, Δtop-1
**+3.2 pp**, ΔRPS **+0.0261**, ΔECE **−0.0054**, Δslope **−0.1645**; the
0.8344 slope fails the 0.85–1.15 gate. NBM t vs NBM empirical: ΔBrier
**+0.0340**, Δlog loss **+0.0849**, Δtop-1 **−11.8 pp**, ΔRPS **+0.0386**,
ΔECE **−0.0171**, Δslope **−0.2177**; the 1.1291 slope passes. The
full-sample metrics above include the selection half, so they are not blind.
Persistence ECE is 0.0103 and slope 0.7686; GFS empirical ECE is 0.0187 and
slope 1.065; GFS Student-t ECE is 0.0134 and slope 0.9127; NBM empirical ECE
is 0.0178 and slope 1.2531; NBM Student-t ECE is 0.0075 and slope 1.0188.
GFS empirical, GFS t and NBM t pass the full-sample slope gate; GFS t's
holdout slope 0.8344 does not. The table is a price benchmark, not an
execution simulation.

### G2 (window 2026-10-04 → 2026-11-08)

| Criterion | Result | Status |
|---|---|---|
| RPS nowcast vs market | 0.1410 vs 0.1455 | Passes by margin |
| Brier nowcast vs market | 0.2023 vs 0.2604 | Passes |
| Log loss nowcast vs market | 0.4707 vs 0.4677 | Does not pass |
| ECE nowcast | 0.0205 (limit 0.02) | At the limit |
| Calibration slope | 1.443 (range 0.85–1.15) | **Does not pass** |
| CRPS vs raw ensemble | Not measured | Pending |
| Forward L2 | 2026-11-10 highest: 55/55 books; 1 bracket with raw depth (KSEA 54-55°F, 234.84 shares), 0 deployable under 10–25%/1–2-tick policy; lowest stale | Partial |
| Forward score | 2026-11-10→11: 220 brackets, Brier 0.0187, log loss 0.0710, ECE 0.0149, slope 0.8320, top-1 0.900; 40 market brackets, model 0.0707 vs market 0.0618, skill -0.1433 | Two targets; slope outside 0.85–1.15; no edge |
| Forward score (epoch 2) | 2026-11-14→21: 880 primary brackets, Brier 0.0186, log loss 0.0663, ECE 0.0075, slope 0.900, top-1 0.875; 194 market brackets, model 0.06695 vs market 0.05228, skill −0.2807; only KLAX (+0.44) and KMIA (+0.04) positive | Eight complete targets; calibration gates pass, market comparison and station stability do not |

**Conclusion:** G2 **not approved**. The result is diagnostic, not an
authorization to trade. The favorable Brier must not be presented as an economic
edge.

`benchmark_closed.py` prints three additional G2 lines because these are the
quantities that actually failed the gate, not the slope alone:

- `G2 <label> support` — the number of winners whose bracket has zero empirical
  residual support, over the event total, and the winning-bracket log loss split
  into zero-support and supported winners (count, sum, mean).
- `G2 <label> top_bins=0.7-1.0` — the 0.7–1.0 reliability bins, each with `n`
  and its `gap` (observed frequency minus mean probability), checked against
  ±0.05. `complete` reports whether all three bins hold pairs, so an empty bin is
  never counted as a passing one; `within` covers the bins that do hold pairs.
- The 06:00 deterministic baseline prints the same top-bin line; its ladder is
  flat, so `bins=0/3` is expected there.

On the 161-event G2 sample the nowcast reports `zero_support_winners=1`
(2026-11-07 KSEA 62-63°F, 4.3438 of 76.5142 nats, 5.7 % of the total) and top
bins `3/3` at gaps `+0.1274`, `+0.1081`, `+0.0985` — all outside ±0.05, which is
the under-confidence the slope already showed.

### Epsilon-floored ladder diagnostic (`--ladder-floor`, not promotion)

`max(count/N, ε)` renormalized, with no Laplace pseudo-count, replaces the
production `smoothing=1.0` ladder only when `--ladder-floor` is passed (the flag
implies `--smoothing 0` and is rejected together with `--smoothing > 0`). The
production and forward-lock ladders are unchanged: without the flag the output
of the same command is byte-identical. ε is validated to `0 < ε < 1/brackets`.

Pinned G2 sample (161 events, KBKF excluded, nowcast cutoff 15:00, in-sample
comparison of floors — ε was **not** tuned on these numbers):

| Ladder | Brier | Log loss | RPS | ECE | Slope | Zero-support winners | Top bins 0.7–1.0 |
|---|---:|---:|---:|---:|---:|---|---|
| `smoothing=1.0` (production) | 0.2062 | 0.4752 | 0.1424 | 0.0210 | 1.4427 | 1/161, 4.3438 nats | 3/3, all outside ±0.05 |
| `--ladder-floor 0.001` | 0.1950 | **0.3984** | 0.1317 | 0.0060 | **1.0050** | 1/161, 6.9167 nats | 2/3 (0.7–0.8 empty), present bins inside ±0.05 |

The current-registry command with KBKF included (`n=180`) moves the same way:
nowcast 0.2178 / 0.4987 / slope 1.4224 → 0.2066 / 0.4204 / slope 1.0042. The
floor buys log-loss insurance on roughly one event in a hundred at about 6.9
nats per hit instead of about 4.3 at the production cap of `(N+1)/(N+11) ≈
0.884`, so the whole ladder can finally exceed 0.95. A fixed
in-sample temperature is still not shipped: walk-forward ladder temperature
(minimum 30 prior events, grid 0.40–2.00) stays a diagnostic.

#### Registration of the challenger track

The floor ships as a second, separately named track, never as a change to the
locked primary:

- `src/polyweather/models/challenger_artifacts.py` derives the challenger
  artifact from a registered nowcast artifact. It reuses that artifact's
  residual groups, `data_cutoff`, `cutoff_hour`, `lead_days` and `n_samples`,
  and adds `ladder_floor`, `base_model_version` and `base_artifact_sha256` to the
  config. The version is `<source version>-floor1e-3` and the family is
  `metar_nowcast_epsilon_floor`, so the source artifact, its registry row and
  any forward-lock manifest stay byte-identical.
- `scripts/nowcast_intraday.py --challenger-floor 0.001` registers that artifact
  once per live version (an existing registration is reused, never rewritten)
  and persists its runs with `--ladder-floor`, without shadow fills. The flag is
  off by default.
- `scripts/predict_brackets.py --ladder-floor ε` accepts the floor only with a
  challenger artifact whose config declares the same ε. The production and
  forward-lock artifacts reject the flag, and a challenger artifact refuses to
  run without it, so a floor can never be persisted under the primary's
  `model_version`.
- `scripts/challenger_weekly.py` picks the new scope up from
  `model_versions.config->>lead_days` without a scope list. The floor value is
  not tuned on any settled target; promotion of this track is not defined in
  v1.

### Forward

The first two reserved targets, 2026-11-10 and 2026-11-11, now have settled
labels: 5 stations, 220 brackets, 22 per station per target. The primary
nowcast scores Brier **0.0187**, log loss **0.0710**, ECE **0.0149**,
calibration slope **0.8320**, top-1 **0.900**. On 2026-11-11 alone it scores
Brier 0.0185, log loss 0.0726, ECE 0.0182, slope 0.7851, top-1 0.900. The
10-bin reliability table is in the scorer's aggregate JSON; most brackets sit
in `[0, 0.1)`. The pooled slope is **outside** `[0.85, 1.15]`, and the
11-11-only slope is also below the range, so this sample does **not** clear G2.
The market comparison is still smaller: **40 brackets** have a timestamped
cutoff book quote. On that subset the model Brier is **0.0707** versus market
**0.0618**, for a Brier skill of **-0.1433** (the model is worse). On
2026-11-11 alone, 25 market brackets give model 0.0440 versus market 0.0414,
skill -0.0622. The secondary ensemble refresh has Brier **0.0662** over 110
brackets on 2026-11-11; on its **64** market brackets model 0.0980 versus
market 0.1058, skill **+0.0746**, which is not enough to offset the primary
route.

The epoch-1 sample is two targets and a small, non-random market subset. It does
**not** demonstrate an edge and must not be presented as one.

Epoch 2 now has eight complete targets, 2026-11-14→21: **880** primary
brackets, of which **194** have a fresh market quote. The locked primary
`nowcast-15-2026-11-12-gfs_seamless-lead1` scores Brier **0.0186**, log loss
**0.0663**, ECE **0.0075**, slope **0.900**, top-1 **0.875**. The calibration
gates pass. On the market-matched brackets, however, the model Brier is
**0.06695 vs market 0.05228**, skill **−0.2807**: the market criterion still
fails. A station breakdown of the same 194 market brackets shows the pooled
result is not station-robust: only KLAX and KMIA beat the market.

| Station | Market n | Model Brier | Market Brier | Skill |
|---|---:|---:|---:|---:|
| KLAX | 32 | 0.02909 | 0.05171 | **+0.4375** |
| KMIA | 50 | 0.03487 | 0.03648 | **+0.0442** |
| KHOU | 31 | 0.00551 | 0.00375 | −0.4688 |
| KSEA | 38 | 0.13203 | 0.08749 | −0.5091 |
| KDEN | 43 | 0.11920 | 0.07493 | −0.5909 |

This is diagnostic, not a station filter: choosing KLAX/KMIA after seeing the
forward test would overfit. It is evidence that one pooled model is not
station-robust and that the next candidate should address local forecast bias
before claiming G2. The calibration-ensemble candidate is a separate diagnostic
as of 11-17:
462 pairs / 190 market, Brier 0.0659, log loss 0.2099, ECE 0.0082, slope 1.035;
on its market subset model 0.1373 vs market 0.1038, skill −0.3227, and the A/B
delta confidence intervals include zero; it remains unpromoted and
inconclusive. The sample is still eight days; 2026-11-22 is not yet due for
settlement and is excluded. G2 remains **not approved**.

The scorer
`scripts/forward_score.py` persisted the latest snapshot with `scored_at`
`2026-11-23T04:33:39Z`, `start` `2026-11-14`, `end` `2026-11-23` and
`required_target` `2026-11-21` as the container’s
`/app/artifacts/forward/latest.json` with status `ok`;
`scripts/audit_forward_predictions.py` reports `ok` with no missing primary
stations.

## 5. Known limitations

1. **No historical L2:** the fill model was only validated on recent snapshots,
   on 3 shadow decisions and on one forward highest target (2026-11-10); there
   is no executable multi-day backtest. The 2026-11-10 `lowest` books are stale
   at cutoff; the collector loop now captures both kinds every 240 s, but cutoff
   validation is pending. The only raw-depth forward bracket had a 228-tick
   spread and **0 deployable capacity** under the 10–25%/1–2-tick policy; the
   100-share fill is not a policy-compliant size.
2. **Small sample:** 159–270 events (161 original, 270 in the post-hoc
   expanded window with KBKF), one season and six stations (five shortlist +
   KBKF).
3. **Denver KBKF:** now registered and backfilled (26,888 METAR, 2,050 labels,
   40,876 forecasts); 38 KBKF events enter the 270-event post-hoc sample and
   37 pass the nowcast filter. The original 161-event benchmark still excludes
   the 19 KBKF events in 2026-10-04→22, so its headline is unchanged.
4. **No `lowest`:** the sample is insufficient and the market is better in the
   limited benchmark.
5. **Calibration:** the nowcast is underconfident (slope > 1); the ensemble
   isotonic is not adopted in production. A 365-day rolling calibration window
   did not materially improve the current-label ablation (Brier 0.7341 vs
   0.7345 expanding), so the expanding window remains the default. The
   post-hoc ladder temperature scaling (walk-forward slope 1.0115, log loss
   0.4741) is a diagnostic only; KSEA degrades and forward A/B is missing.
6. **Real fee:** the taker formula is validated offline, but not against a real
   fill; the weather fee in Gamma comes back empty.
7. **Latency:** pure inference is < 1 ms, but the end-to-end path (DB, network,
   process, execution) was not measured.
8. **Difficult market:** external evidence and the benchmark show that beating
   the price is not demonstrated.
9. **Capacity gate is new:** `plan_buy_order` now caps size to 10% of visible
   depth and depth within 2 ticks of mid, but no forward BUY has passed it; the
   only raw-depth 2026-11-10 bracket would be rejected. Paper fills and more
   targets must validate the policy.
10. **Blend is research:** the logit nowcast-market blend improves Brier/log
    loss/RPS on 157 closed events, including both halves of the temporal split
    and a walk-forward selection (n=125; blend Brier 0.1811, log loss 0.3832,
    RPS 0.1187 vs same-target nowcast 0.1982/0.4675/0.1417 and market
    0.2576/0.4715/0.1530; weight chosen only from earlier dates; station-level
    log loss/RPS wins 5/5 but Brier only 3/5). Market-entropy regime terciles
    are **exploratory and post hoc** (`q1=0.2419`, `q2=0.7425`, thresholds
    computed on all rows; date-cluster bootstrap, 2,000 resamples; 42/42/41
    rows). High: blend 0.4141/0.7867/0.2717 vs nowcast 0.4462/0.9092/0.3104
    and market 0.4900/0.8744/0.3001; the blend is lower on all three, but the
    Brier delta CI includes zero vs market [-0.1480,+0.0010] and vs nowcast
    [-0.0778,+0.0141]. Mid: blend 0.1313/0.3214/0.0855 vs nowcast
    0.1298/0.3496/0.0946 and market 0.2874/0.5256/0.1616; it beats the market
    on all three and the nowcast on log loss/RPS, while nowcast Brier is
    slightly lower (0.1298 vs 0.1313; CI vs nowcast [-0.0282,+0.0296]
    includes zero). Low: blend 0.0035/0.0512/0.0025 vs nowcast
    0.0245/0.1542/0.0240 and market 0.0011/0.0240/0.0007; it beats nowcast but
    loses to market (Brier delta CI vs market [+0.0016,+0.0031]). The market
    input is L1 (normalized last trade), so the result is non-executable;
    historical L2, fees/spread are missing, and the 2026 closed sample is not
    blind. It is not adopted in production.
11. **The production nowcast edge is regime-dependent:** on the same 157
    closed events, market-entropy terciles are exploratory/post hoc
    (`q1=0.2365`, `q2=0.7784`; n=53/52/52; date-cluster bootstrap). Mid:
    nowcast Brier 0.1299 vs market 0.2906 (delta CI [-0.2541,-0.0657]) and
    better log loss/RPS. High: Brier 0.4525 vs 0.4818 but the delta CI
    includes zero [-0.1223,+0.0627], and log loss 0.9170 vs 0.8440 and RPS
    0.3080 vs 0.2827 are worse. Low: 0.0241 vs 0.0010 (delta CI
    [+0.0192,+0.0275]); the market wins. The pooled nowcast advantage is
    therefore concentrated in mid entropy, not uniform, and this diagnostic
    is not a promotion claim. In the post-hoc 270-event expansion
    (with KBKF), mid remains `[−0.2108,−0.0227]`, but low's interval becomes
    `[−0.0065,+0.0353]` (includes zero) and high remains non-significant.
    Station-level log loss is worse at KLAX/KSEA with KHOU mixed; KBKF, KDEN
    and KMIA support the nowcast. The result is not uniformly station-robust,
    and the expansion is nested/post-hoc rather than independent.

## 6. Operational and change contract

### Decision layer

The model produces a bracket probability; the decision layer decides whether and
how much to paper-trade it. It is deliberately conservative and does not change
any probability, version or evaluation rule above:

- **Both sides per bracket.** For every candidate market the paper path
  (`scripts/shadow_fills.py`, `logic_version=6`) prices the YES side at the
  point probability `p` with the `p_lcb` gate against the stored YES ask ladder,
  and the NO side at `1 - p` with the `1 - p_ucb` gate against the mirror of the
  YES bid ladder (`NO ask = 1 - YES bid`, the same contract as
  `execution/relative_value.py`, with the taker fee charged on the NO price).
  The side with the higher net edge after fees is kept, so a bracket is never
  evaluated as YES only. The collector subscribes to YES tokens only, so a NO
  ask is never taken from a stored NO book: when the book has no usable bid the
  row is counted as `NO_BOOK` and no NO side is invented.
- **Gates.** `plan_buy_order` enforces `expected_edge >= min_edge` on the
  conservative probability and returns no plan otherwise; the risk gate
  (`RiskLimits`) re-checks the same edge. Only one `BUY` per event survives, so
  correlated brackets or the two sides of one ladder cannot add worst-case
  exposure.
- **Sizing.** Kelly uses the point estimate `p`; `p_lcb` is only the edge gate.
  The unit cost is the fill cost at the final share count, not the maximum-size
  probe, and the probe itself is taken without the gate so a row that only
  clears `min_edge` at a smaller size is not dropped. Default fraction is 0.25
  of bankroll, multiplied by the scope-local drift multiplier.
- **Settlement.** A YES buy pays when the bracket settles, a NO buy when it does
  not; `shadow_decisions.side` records which contract was filled, and P&L is
  stored only for the selected `BUY`.

This layer changes paper/shadow bookkeeping only. It reuses the locked
probabilities and does not re-tune, rescale or re-select them; the locked
versions and the evaluation rules of sections 2–4 are unchanged, and **G2
remains not approved**.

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
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 \
  --nowcast-cutoff 15 --max-price-age-min 30 \
  --blend-weights 0,0.25,0.5,0.75,1 \
  --blend-min-history 30 --blend-objective brier --blend-group station
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 \
  --nowcast-cutoff 15 --max-price-age-min 30 \
  --blend-weights 0,0.25,0.5,0.75,1 \
  --blend-min-history 30 --blend-objective brier --blend-group regime
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 \
  --nowcast-cutoff 15 --ladder-floor 0.001 --report-json artifacts/g3-floor.json
.venv/bin/python scripts/evaluate_predictions.py \
  --forward-only --forward-lock docs/forward-lock-2026-12-06.json \
  --aggregate --json
.venv/bin/python scripts/audit_forward_predictions.py \
  --lock docs/forward-lock-2026-12-06.json
.venv/bin/python scripts/forward_coverage.py --start 2026-12-06
```

The benchmark uses normalized last-trade prices and does not include costs; its
numbers are not PnL.
