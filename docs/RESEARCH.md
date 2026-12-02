# Research — PolyWeather

> Closing date: 2026-11-10. Primary sources consulted live (Gamma, CLOB, Polymarket docs, NautilusTrader, PyPI/GitHub, Open-Meteo, Aviation Weather, IEM, HKO) and public literature. Where a data point is an inference, it is marked **[INFERENCE]**.

> **Update 2026-11-12 — NautilusTrader `2.0.0rc9` and Polymarket Protocol V2.**
> `2.0.0rc9` was released on 2026-11-10; it is the latest v2 pre-release and the
> project now pins it. Verified locally: the full pytest suite passes, the native
> loader loads a v1 weather market, the same loader loads a v2 canary weather
> market, and the WSS dry-run/live smoke complete. Stable is still `1.231.0`;
> there is no stable 2.0. The material change is Polymarket Protocol V2 support.
> Polymarket's rollout starts **2026-11-23 08:30 ET** with NYC highest, Warsaw
> highest and Munich lowest; **2026-11-24** moves the remaining weather markets.
> Existing CTF v1 markets keep their contracts. The application layer is now
> dual-read: `parse_weather_event_slug` accepts `polyv2-...` (including
> `atomic`), Gamma parses `positionIds`/`version`/`feeSchedule`/`resolutionStatus`,
> discovery queries both protocol versions, and catalog/WSS/book collection and
> storage select the version-specific outcome ID. Live audit 2026-11-12:
> 206 current/future events / 2,267 markets (1,903 v1 + 364 v2), 0 ladder or
> metadata anomalies. V2 current CLOB books are empty (`bids=[]`, `asks=[]`),
> so executable liquidity remains v1 until Polymarket seeds V2.

## 1. Summary of findings

1. **Polymarket.com daily temperature markets are transitioning from CTF v1 to Protocol v2.** At the 2026-11-10 probe, Gamma and CLOB returned `version: "v1"` for the London/NYC production events; v2 weather canaries already exist. Production V2 weather starts 2026-11-23 (NYC highest, Warsaw highest, Munich lowest) and the remaining weather markets follow on 2026-11-24. Existing v1 markets keep their contracts. The native NautilusTrader adapter is version-aware; `marketProtocol: null` is another field and does **not** prevent loading the instrument.
2. **Settlement is not "the actual temperature".** Most Polymarket.com events settle on the **highest** or **lowest** of the **routine METAR** reports for the local day, excluding only the lines that start with SPECI (unlabeled lines count as routine). It uses the tenths from the `T` remark if present; otherwise, the integer from the body. Half-up rounding. If there is no data, the fallback is Weather Underground and, if that also fails, the lowest bracket. **The source/station is declared per event** in `resolutionSource`/description: Denver 2026-10-04→22 used NOAA KBKF, not AWC KDEN. It is a different statistic from the one used by Kalshi (CLI), Weather Underground or public forecasts.
3. **Polymarket US is another product.** It settles with the NWS Daily Climate Report (CLI), in local standard time, for 5 cities. The Polymarket.com parser cannot be reused.
4. **Fees could not be confirmed from Gamma in the probe:** `fees` came back empty/null in 2,068 current markets. CLOB exposes `maker_base_fee`/`taker_base_fee` (1000 in the London market consulted), but the exact semantics must be validated with a real fill. The documented formula remains `0.05 × C × p × (1-p)`; one must not assume the fee is zero just because Gamma does not return it.
5. **The market is larger than the first page suggested:** with full pagination, the 2026-11-10 probe returns **226 active events** (188 current/future), **2,486 brackets** (2,068 current/future), **~$501k in 24 h volume** and **~$3.8M in liquidity** across current/future events. These are lower bounds: `volume24hr` is missing in several markets. Gamma's first page only returns 100 events; confusing it with the full universe was a corrected mistake.
6. **The tag listing is not complete:** `GET /events?tag_slug=weather` can omit valid events (Nov 10/11 appear by `slug` but not on the first page of the tag). Discovery must paginate and, for target cities/dates, try canonical slugs `highest|lowest-temperature-in-{city}-on-{month}-{day}-{year}`.
7. **Public evidence suggests the market is hard to beat.** On Kalshi, the mid beat a calibrated EMOS on Brier/log loss/RPS over 7,658 events; a taker backtest with that model lost −6.0% ROI. The edge must be specific (settlement, intraday, microstructure), not generic.
8. **NautilusTrader:** latest v2 = `2.0.0rc9` (pre-release, 2026-11-10); latest stable = `1.231.0`. The plan pins the exact RC, not "latest". rc9 adds Polymarket Protocol V2 market data, execution, reporting and resolution, plus V2 split/merge/redeem. The adapter supports data, execution, reconciliation and position ops for CTF v1/v2. Settlement does not redeem automatically: redemption is an explicit `PolymarketPositionClient` operation (Deposit Wallet). It does not bring weather data. **The app layer must still be made v2-aware; see the 2026-11-12 update above.**
9. **Historical market data is scarce:** prices at coarse granularity and no historical L2. For a serious backtest one must collect books forward and use a conservative spread model for the past.

## 2. Polymarket: surfaces and mechanics

### 2.1 Two platforms

| Dimension | Polymarket.com (global) | Polymarket US |
|---|---|---|
| Regulation | Offshore/global | US, CFTC-regulated |
| Weather | Daily temperature, 50 METAR stations + HKO | Temperature Contracts, 5 cities |
| Settlement | Per-event rule (`resolutionSource`); usually routine METAR (`aviationweather.gov`); Denver early = NOAA KBKF | NWS CLI |
| Day | Local calendar | Local standard time (LST) |
| Unit | °C international / °F US | °F / °C |
| API | Gamma + CLOB + Data API + WSS | Own documentation/API |
| NegRisk | Yes, in many events | Does not apply the same way |

**Decision:** v1 is Polymarket.com only. Polymarket US is evaluated once the global system is validated and there is regulatory/API clarity.

### 2.2 Events, markets and brackets

- An **event** groups several mutually exclusive **markets** (temperature brackets).
- Each market is a binary YES/NO token; prices are expressed as a probability (0-1).
- Brackets are mutually exclusive and, in general, exhaustive: one and only one outcome pays 1.
- `negRisk: true` allows converting the NO of one outcome into the YES of the others; it improves capital efficiency.
- Gamma exposes metadata: `slug`, `question`, `description`, `resolutionSource`, `endDate`, `clobTokenIds`, `outcomes`, `outcomePrices`, `volume`, `liquidity`, `orderMinSize`, `orderPriceMinTickSize`, `fees`, `negRisk`, `version`.

**Pitfall:** `endDate` is not the operational cutoff. In the observed markets it appears at midday UTC of the target day (e.g., 12:00Z on 9-Nov for the 9-Nov London market), not at the end of the local day. The cutoff must be derived from the rule/station, not from `endDate`.

### 2.3 CLOB, WSS and Data API

| Surface | URL | Use |
|---|---|---|
| Gamma | `https://gamma-api.polymarket.com` | Discover events/markets, metadata, rules |
| CLOB REST | `https://clob.polymarket.com` | Books, prices, orders, auth |
| Data API | `https://data-api.polymarket.com` | Positions, activity, trades, price history |
| Market WSS | `wss://ws-subscriptions-clob.polymarket.com/ws/market` | `book`, `price_change`, `tick_size_change`, `last_trade_price`, `new_market`, `market_resolved` |
| User WSS | `wss://ws-subscriptions-clob.polymarket.com/ws/user` | Own orders and trades (requires auth) |

- The **market channel** delivers `book` (snapshot), `price_change` (deltas), `tick_size_change`, `last_trade_price` and lifecycle events.
- Validated locally on 2026-11-10 with the native data client: subscription to book/quotes/trades, `QuoteTick` 0.48/0.51 and a managed book of 19 bids/29 asks (`update_count` 49→51) in 20 s; the adapter reconnected after an initial reset.
- The **user channel** delivers `order` and `trade`; it requires an API key/secret/passphrase.
- The **orderbook** is public without auth; trading requires auth and allowance.
- The **Data API** uses a cursor envelope; it is useful for positions/activity, not for building the book in real time.
- Prices are probabilities; `0.65` = 65%. The spread is charged separately; the fee is applied at execution.

**Implication:** the system needs two clients: a data client (public, REST/WSS) and an execution client (auth, CLOB). Nautilus can do both, but the model and the weather data are external.

#### `/prices-history` probe (2026-11-10)

- `GET /prices-history?market=<token>&startTs=<ts>&endTs=<ts>&fidelity=1`, **without `interval`**, returned 935 points for a 2-day window; this is the form used by the backfill.
- Adding `interval=max` to the same window reduced the series to 2 points: `max` applies downsampling. Do not use it for fine backfill.
- `interval=1w` with `fidelity=1` returned HTTP 400: `minimum 'fidelity' for '1w' range is 5`.
- The documented/observed granularity is used as follows: 1 min ≤7 d; 5 min 7–60 d; 30 min 60–90 d; 180 min >90 d.
- It is still unconfirmed whether `p` is mid, last or a sample; compare against the live book before using it as execution.
- Audit 2026-11-10: 90 current quotes from `book_snapshots` gave a median spread of 1¢, p90 of 4¢ and ask sizes of 5–20 shares in several brackets; there is no historical L2. Closed events use `/prices-history` with **fidelity 15 min**; that is why the economic benchmark applies `--price-lag-sec 900`, not 60 s. A 60 s lag does not cross the bar and proves nothing.
- Economic sensitivity with raw price, +5¢, 5% fee, 30 min freshness and 900 s lag: point p 55 trades/+48.5% ROI; Wilson LCB 57 trades/+41.3%; +2¢ 67 trades/+46.2%. **It is not an executable edge:** the fill has no ask/depth, the cutoff/threshold/LCB are in-sample and the available size is not modeled; without forward L2 and paper fills, one does not trade.

### 2.4 Fees and rebates

The fees doc defines:

```
taker_fee = 0.05 × C × p × (1 - p)
```

- `C` = executed shares; `p` = execution price.
- Maker fee = 0.
- Rounded to 5 decimals; the minimum fee is 0.00001 USDC; very small fees can round to zero.
- The fee is charged at execution; it is not included in the order.
- Maker rebate = 25% of the equivalent fee generated by the takers that fill your liquidity, prorated.
- **Probe:** Gamma returned `fees` empty/null in the 2,068 current markets; CLOB exposes `maker_base_fee`/`taker_base_fee` (1000 in London). The claim that `fees.rate=0.05` is active in weather **was not verified**. It must be validated with a real fill; the model cannot assume a zero fee.

**Examples per share (if the documented formula applies):**

| Price | Taker fee | % of notional | Taker round-trip fee |
|---|---|---|---|
| 0.10 | 0.0045 | 4.5% | 0.0090 |
| 0.25 | 0.009375 | 3.75% | 0.01875 |
| 0.50 | 0.0125 | 2.5% | 0.025 |
| 0.75 | 0.009375 | 1.25% | 0.01875 |
| 0.90 | 0.0045 | 0.5% | 0.009 |

**Implication:** at extreme prices, the absolute fee drops but the relative weight rises. A 1¢ edge at `p=0.1` is insufficient. An absolute edge after fee, spread and slippage is required, along with confirmation of the real fee.

### 2.5 NegRisk

- In a negRisk event, the outcomes are mutually exclusive and exhaustive.
- You can convert the `NO` of one outcome into the `YES` of all the others (except your own), and vice versa.
- This enables price-sum arbitrage and better use of capital, but it requires on-chain contracts and gas.
- The Nautilus adapter supports negRisk orders and position ops; the **conversion/arbitrage** is a separate on-chain operation and is evaluated separately with SDK/contracts.

### 2.6 Polymarket.com settlement

The public rule (market description + wethr.net guide):

1. Source: the one declared by the event in `resolutionSource`/description. Usually they are **routine METAR** reports from `aviationweather.gov` for the specified station; there are exceptions (Denver 2026-10-04→22: NOAA **KBKF**, not KDEN; HKO; Weather Underground fallback).
2. Day: local calendar of the station (local midnight to midnight, with DST).
3. Only the lines that start with **SPECI** are excluded; a line without a METAR/SPECI label counts as routine.
4. The temperature is taken from the report:
   - If the `T` remark (tenths) exists, that value is used (e.g., `T01280028` → 12.8 °C).
   - If not, the integer from the body is used (e.g., `07/06` → 7 °C).
5. If the contract is in °F, it is converted from °C to °F.
6. It is rounded **half-up** to the integer.
7. Settlement is the **highest** or the **lowest** of those values for the local day, depending on the event.
8. Resolution is taken at the issuance of the first METAR of the following day, or at 11:59 PM ET of the following day. Corrections count until the first data of the following day is published.
9. If there is no routine observation with a temperature, **Weather Underground Daily Observations** is used; if that also fails, the market resolves to the **lowest bracket**. The "last fair price" is the Polymarket US rule, not the global one.

**This is critical:** a model that uses the Weather Underground maximum (which includes SPECI) or the CLI (which may use another window/station) is solving a different problem. The model must predict the contract's statistic, including the highest/lowest direction.

**Parsing example:**

```
METAR KLGA 092351Z 30017G28KT 10SM FEW060 13/03 A2994 RMK AO2 SLP137 T01280028 10150 20128
```

- `T01280028`: temperature 12.8 °C, dewpoint 2.8 °C. This is the value that settlement uses for this report.
- `10150 20128`: maximum/minimum of the last 6 hours (group 4); it is informative and is **not** used for per-observation settlement.
- For the °F contract: 12.8 °C × 9/5 + 32 = 55.04 °F → half-up → 55 °F.
- The day's settlement is computed with the `T` (or the body) of each routine report, not with the 10150/20128 group. A `15.0 °C` only counts if it appears as the temperature of another report.

**Half-up rounding:**

| Value | Result |
|---|---|
| 13.9 °C | 14 °C |
| 16.5 °C | 17 °C |
| -8.5 °C | -8 °C |
| 18.3 °C → 64.94 °F | 65 °F |
| 17.8 °C → 64.04 °F | 64 °F |

**Brackets:**

- °C, width 1: `[k-0.5, k+0.5)` after half-up rounding.
- °F, width 2: `[k-0.5, k+1.5)`.
- Low tail `k or below`: `(-∞, k+0.5)`.
- High tail `k or above`: `[k-0.5, +∞)`.

**Stations and pitfalls:**

- NYC: LaGuardia (KLGA), not Central Park (KNYC).
- Chicago: O'Hare (KORD), not Midway (KMDW).
- Denver: **KDEN** since ~23 Oct 2026; the highest events of **2026-10-04→22** resolved at **KBKF** (Buckley SFB, NOAA hourly), not KDEN. Validate `resolutionSource` per event.
- Paris: Le Bourget (LFPB), not Charles de Gaulle.
- London: London City (EGLC), not Heathrow.
- Hong Kong: Hong Kong Observatory (HKO), not VHHH.
- DST: the local day can have 23/25 hours; use an IANA timezone, not a fixed offset.
- Corrections: a corrected METAR can change the outcome; the market may not reprice.

### 2.7 Polymarket US settlement

The official FAQ:

- Settlement: NWS Daily Climate Report (CLI) published by the local office.
- Day: local standard time (LST), not local time with DST.
- Cities: NYC (KNYC/Central Park), Chicago (KMDW/Midway), San Francisco (KSFO), Miami (KMIA), Los Angeles (KLAX).
- Settlement: 8:00 AM ET of the following day; if the CLI is inconsistent with the 24 h METAR, it can be delayed to 11:00 AM ET.
- If there is no data within a week, it settles at the last fair market price.
- It must not be confused with Polymarket.com: stations, source and day are different.

**Verified 2026-11-10:** `https://api.weather.gov/products/types/CLI/locations/{NYC,MDW,SFO,MIA,LAX}` returns an `@graph` with `CLI` products; `https://api.weather.gov/products/{id}` returns `productText`. The parser takes the date from `CLIMATE SUMMARY FOR <MONTH> <day> <year>` and the `MAXIMUM`/`MINIMUM` lines from the `TEMPERATURE (F)` section. **It only persists final reports** (`YESTERDAY`); the afternoon preliminary product (`VALID TODAY AS OF...`, `TODAY` section) is rejected because the day has not ended yet. The 5 final products of 2026-11-09 gave high/low: NYC 58/50, MDW 61/39, SFO 72/54, MIA 85/75, LAX 86/64. The client requires a `User-Agent`; `collect_cli.py` only writes labels for the `polymarket_us:*` stations, with `input_source=nws_api:<product_id>` so that corrections are preserved as new rows.

### 2.8 Hong Kong

- The Polymarket.com Hong Kong market settles with the **Hong Kong Observatory**, not with METAR.
- HKO publishes the daily maximum (CLMMAXT) in CSV/API.
- Verify the unit, the rounding and the local day; do not assume the METAR parser applies.
- It is a special case in the `SettlementSpec`.

### 2.9 Trading window

- `acceptingOrders` and `accepting_orders` can remain `true` after Gamma `endDate` (12:00Z of the target day) and CLOB `end_date_iso` (00:00Z of the target day). In the probe, the London 10-Nov market was still accepting at 01:30Z on 10-Nov, with `end_date_iso=2026-11-10T00:00:00Z`.
- Neither `endDate` nor `end_date_iso` must be used as the cutoff. The operational cutoff is a risk decision: 30-60 min before local midnight, with margin; cancel everything.
- Do not trade markets that are already resolving, in dispute or with degenerate prices (e.g., 0.999/0.001) even if `acceptingOrders=true`.
- Monitor `closed`, `acceptingOrders`, `market_resolved`, `umaResolutionStatus`, the book and the settlement source.

## 3. NautilusTrader

> **Note (2026-12-01):** this section is the 2026-11-10 research record. `nautilus_trader` was removed as a dependency in task `drop-nautilus-lean-storage`; the feed now uses Polymarket's own market WebSocket directly and the fill engine is in-repo (see `docs/ARCHITECTURE.md` §8).

### 3.1 Versions

| Version | Status | Date | Notes |
|---|---|---|---|
| `2.0.0rc9` | Pre-release | 2026-11-10 | Latest v2 on PyPI/GitHub; Polymarket Protocol V2; Python 3.15 |
| `2.0.0rc8` | Pre-release | 2026-10-29 | Previous pin; Rust-native core |
| `2.0.0rc7` | Pre-release | 2026-10-15 | — |
| `2.0.0rc6` | Pre-release | 2026-10-05 | — |
| `1.231.0` | Stable | 2026-08-02 | Latest stable; Python ≥3.12,<3.15 |

- There is no stable `2.0.0` as of 2026-11-12.
- The plan pins `nautilus_trader==2.0.0rc9`; it does not use `latest`.
- If the smoke test/Gate 0 fails, fallback: `1.231.0` (verifying the adapter) or a thin execution layer with `polymarket-client` + Nautilus backtest.

### 3.2 Polymarket adapter

Capabilities documented and partially verified (smoke 2026-11-10):

- Native integration for Polymarket CLOB, in Rust and Python.
- Instruments: **BinaryOption**.
- Classes exported in `2.0.0rc9`: `PolymarketDataClientConfig`, `PolymarketExecutionClientConfig`, `PolymarketDataClientFactory`, `PolymarketExecutionClientFactory`, `PolymarketInstrumentProviderConfig`, `PolymarketDataLoader`, `PolymarketFeeModel`, `PolymarketPositionClient`, `PolymarketSessionKeyClient`.
- Data: L2 books (deltas), quotes, trades, resolution.
- Execution: LIMIT/MARKET orders; GTC, GTD, FOK, IOC; `post_only`.
- Auth: API key/secret/passphrase; USDC/pUSD allowance.
- Fees: native `PolymarketFeeModel`; `get_commission(order, fill_quantity, fill_px, instrument)`. The exact semantics of weather fees is still unvalidated with a fill.
- Settlement: `InstrumentClose`/resolution; settlement does not redeem; `PolymarketPositionClient` can redeem CTF/V2 in the Deposit Wallet.
- NegRisk: supports data/orders and position ops; conversion/arbitrage is evaluated separately.
- Limitations: no weather data; no book history; no automatic redemption; no stop orders; one live instance per process.

### 3.3 Evidence of loading weather markets

2026-11-10 probe on the London lowest 10-Nov market (`lowest-temperature-in-london-on-november-10-2026-3corbelow`):

- Gamma: `version: "v1"`, `marketProtocol: null`, `negRisk: true`, `acceptingOrders: true`, `closed: false`.
- CLOB: `/book` responds without auth; tick 0.001; min 5; `maker_base_fee`/`taker_base_fee=1000`.
- `PolymarketDataLoader.from_market_slug(slug)` is async; `loader.instrument` returned a `BinaryOption` with `currency=pUSD`, `price_precision=4`, `size_precision=6`, `price_increment=0.001`.
- `instrument.info` contained `market_version=v1`, `event_id`, `token_id`, `condition_id`, `market_id`, `question_id`, `market_slug`.
- **Risk found:** the `BinaryOption` `expiration` = `2026-11-10T12:00Z` (Gamma `endDate`), before the local day ends (23:59Z) and before settlement (~03Z on the 11th); `min_quantity=None` despite the CLOB minimum of 5. Do not use the instrument expiration as the cutoff.
- The native loader loads weather markets; it does not require an adapter factory.
- The in-house catalog mapped 188 current/future events and 2,068 brackets with 0 ladder errors; the native instrument was loaded for one London bracket.
- Metadata audit 2026-11-10: 2,068/2,068 v1 markets, min size 5, tick 0.001/0.01, `negRisk=true`, `feesEnabled=true`, `makerBaseFee=takerBaseFee=1000`, `acceptingOrders=true`; 0 anomalies. `scripts/market_metadata.py`.
- Spread/depth snapshot 2026-11-10: shortlist 5/5 with median spread ≤5¢ (LA 1.70¢, HOU 1.95¢, DEN 0.60¢, SEA 0.60¢, MIA 1.30¢); median top depth 49-191. It is a single cut, not a multi-day sample. `scripts/spread_report.py`.

2026-11-12 probe with `2.0.0rc9` on a V2 canary market
(`polyv2-highest-temperature-atomic-in-nyc-on-october-27-2026-52-53f`):

- Gamma: `version: "v2"`, `positionIds` present, `conditionId` with the
  per-bracket suffix, `feeSchedule` `{rate: 0.05, exponent: 1, takerOnly: true,
  rebateRate: 0.25}`.
- `PolymarketDataLoader.from_market_slug` returned a `BinaryOption` with
  `market_version=v2`, `currency=pUSD`, `price_precision=4`,
  `price_increment=0.0100`; `instrument.id` uses `{condition_id}-{token_id}`.
- Our application now matches the adapter: the V2 slug parses, Gamma selects
  `positionIds`, discovery uses `version=v2` for V2 slug lookup, and the native
  loader returned the expected `market_version=v2` and position ID. Current V2
  books are empty, so dual-read is complete for data/catalog but execution still
  has no V2 liquidity to trade.

**Risk:** it is an RC. The data client/WSS was validated on 2026-11-10 with the London market (quote 0.48/0.51 and managed book). The exec client, resolution, fees and redemption still need to be tested with a real market before building the strategy.

### 3.4 Backtesting

- `BinaryOption` has an expiration and a 1/0 payoff; the backtest must inject the close/settlement and reconcile positions. Do not assume automatic settlement without verifying it.
- Fees: use the native `PolymarketFeeModel`; if replicated in research, validate `0.05 × C × p × (1-p)` for taker and 0 for maker against a real fill.
- Fill model: for L2, walk the book; for mid-only, a spread/slippage model; for maker, fill probability and markout.
- Data: `QuoteTick`/`OrderBookDelta`/`TradeTick`; for the past without L2, build synthetic quotes from mid + spread model and document the limitation.
- Latency: 1-5 s realistic (API + signing); the CLOB is off-chain, but signing and the network add up.
- Custom data: weather predictions and observations can be injected as custom data or precomputed outside and consumed in the strategy.

### 3.5 Implications

- Nautilus is the execution/backtest engine, not the model.
- The model lives in a separate service; the strategy consumes predictions.
- The strategy is thin: fair value, edge, sizing, orders.
- The adapter saves months of integration, but it does not eliminate the RC risk.

## 4. Weather data

### 4.1 METAR

| Source | Use | Coverage | Limits |
|---|---|---|---|
| Aviation Weather Center API | Live METAR and archive | Global; archive ~30 days | ~100 req/min; use the exact `resolutionSource` URL of the market |
| IEM ASOS archive | Historical US METAR | ASOS stations, decades | `report_type=3` routine, `4` SPECI; may not include corrections; does not cover international well |
| NCEI ISD / Ogimet | International history | Global | Variable format and latency; validate against resolutions |
| NWS CLI | Polymarket US | 5 cities | Text product; parsing |
| HKO CLMMAXT | Hong Kong | History | CSV/own format |

- The parser must handle the `T` group, integer body, negative `M`, `RMK`, corrections, missing reports and station changes.
- **Classification rule:** only lines that start with `SPECI` are excluded; a line without a `METAR`/`SPECI` label counts as routine. `COR` does not change the classification, but it marks a revision.
- The `resolutionSource` URL includes the station, date and window (`hours=30`); it is the authoritative source for the label. Save the raw snapshot and its hash.
- Live validation 2026-11-10: 69 UMA resolutions confirmed **in the aligned subset** (5 US stations, highest+lowest, dates 2-8 Nov), 0 mismatches between the parser and the winning bracket. The sweep omits 5 unresolved events and 6 without a clear winner; it is reproducible with `scripts/sweep_settlements.py --days 8`, which now derives the station from `resolutionSource` and counts `station_mismatch`. It does **not cover** the 19 Denver events of 2026-10-04→22 resolved at KBKF, nor does it validate non-METAR sources. London 9-Nov: 48 observations, settlement 10°C, market 1.0 — matches.
- The earlier Miami 7-Nov probe showed 72-73°F vs 74-75°F with prices 0.012/0.985 and markets still open. It could not be confirmed whether it was a different bracket, a source vintage or a dispute; **do not use it as validation**. The clean validation is the 69 resolutions of the aligned subset above, not a universal validation of all rules.
- IEM is the practical basis for the US backtest, but validate against official resolutions and use the `resolutionSource` URL (AWC if the event declares METAR) for the last 30 days. For international, resolve the historical source first before promising a backtest.

### 4.2 Forecasts

| Source | Model | Resolution | Horizon | Archive | License |
|---|---|---|---|---|---|
| Open-Meteo Ensemble | GFS/ECMWF/ICON | 0.25°/global | ~2 weeks | Free | Non-commercial |
| Open-Meteo Historical Forecast | Various | ~0.25° | 2021/2022+ | Free | Non-commercial |
| Open-Meteo Previous Runs | Various | ~0.25° | 2024+ | Free | Non-commercial |
| Open-Meteo Single Runs | ECMWF/others | ~0.25° | 2024+ / 2026+ | Free | Non-commercial |
| NOAA NBM | NBM | ~2.5 km | 10 days | Free | Public |
| NOAA HRRR | HRRR | 3 km | 48 h | Free | Public |
| ECMWF Open Data | IFS | 0.25° | 10 days | Free | CC-BY-4.0 |
| NWS API | Forecast | Variable | 7 days | Free | Public |

**Critical point for backtest:** use **Previous Runs** or **Single Runs** to reconstruct what was known at each moment. The Historical Forecast API is useful for training/climatology, but it does not guarantee the exact vintage of each run. If the vintage cannot be reconstructed, the backtest must declare it and use a conservative version.

**Verified 2026-11-10:** `ensemble-api.open-meteo.com/v1/ensemble` returns 31 members for `gfs_seamless` (control + 30) and 51 for `ecmwf_ifs025`, 72 hourly hours with `forecast_days=3`, in °C. The payload **does not include `run_time`**; it includes `generationtime_ms`, which changes on each request. That is why the collector stores `run_time=NULL`, uses the reception `fetched_at` (after the response) as a conservative vintage and deduplicates by a hash of the values (`content_hash`), not by the raw payload. This is enough to start collecting PIT, but it **does not reconstruct past cycles**: for a historical backtest one must use Previous Runs/Single Runs or accept the limitation and not claim that the exact run was known. `scripts/collect_forecasts.py` inserted 10 runs / 29,520 values; the second execution inserted 0.

### 4.3 Quality and coverage

- US stations have better coverage (NBM/HRRR/GFS/ECMWF) and reliable METAR.
- International: Open-Meteo/ECMWF/GFS; fewer local models; watch out for HKO.
- Daily maximum temperature forecasts are not the same as the hourly trajectory; intraday nowcast needs the trajectory.
- Ensemble spread is not enough; calibrate with historical errors per station/lead/season.

## 5. Efficiency and modeling evidence

### 5.1 EMOS

- Gneiting et al. (2005): Ensemble Model Output Statistics, a predictive distribution calibrated with minimum CRPS.
- Typical form: `T ~ N(a + b·mean(ensemble) + c·spread, d + e·spread)`; Student-t variants for tails.
- In Kalshi studies, EMOS improved CRPS vs the raw ensemble, but did not beat the market on Brier.
- **Lesson:** calibrating the distribution is necessary, but not sufficient to beat a liquid market.

### 5.2 Public evidence

| Study/repo | Finding | Implication |
|---|---|---|
| `ethanliii/kalshi-weather-edge` | 7,658 events, 24 series: EMOS CRPS 1.26 vs 1.82 °F; Brier 0.697 vs market 0.560; log loss 1.380 vs 1.026; taker backtest −6.0% ROI (CI −7.4%, −4.7%) | Post-processing improves the distribution, but it is not enough to beat the price |
| `AryemanGuptaMathur/prediction-market-calibration` | Model-vs-market journal: the model improves CRPS after calibrating width/bias, but the market remains sharper; it does not trade until beating it out of sample | Measurement discipline matters more than the model |
| Kalshi research repos (various) | Small samples; results sensitive to the period; fees/spread decisive | The edge must be statistically robust and economic |

**Caveat:** this evidence is from Kalshi, not Polymarket. Polymarket weather is newer and less liquid; there may be inefficiencies, but also more resolution risk and less capacity. It must be measured, not assumed.

### 5.3 Implications

- Prioritize H1/H2/H3 (settlement, intraday, stale ladder) over "better weather model".
- Use the market as an expert and as a benchmark; not as truth.
- Require statistical and economic significance; do not optimize Brier in isolation.
- Measure per station/region; the average can hide failures.
- Correction audit: IEM brings `is_correction` (KDEN 325, KHOU 668, KLAX 623, KMIA 1,725, KSEA 100 over ~30k reports per station). When recomputing the partial maximum at 15:00 for 180 station-days, excluding corrections changed the value in only 2 (KHOU 2026-10-12, KDEN 2026-10-20). There is no historical `fetched_at` of publication, so a correction with a timestamp before the cutoff but published afterwards is still an unmeasurable residual leak; the economic benchmark does not correct it.
- Settlement alignment: `scripts/audit_settlement_alignment.py --start 2026-10-04 --end 2026-11-08 --kinds highest` compared the market winners against the METAR label value (the `bracket` field of `settlement_labels` is empty because the backfill did not have the ladder, which is why the winning bracket's range is compared). With KBKF now registered the original window is **180/180 match**, 0 mismatches; the historical pre-KBKF run was **161/161**, excluding 19 Denver events because KBKF was not in the registry. The 161-event benchmark headline is retained separately. This extends the 69/69 UMA validation (2-8 Nov) to the entire benchmark period.

## 6. Market data: availability and limits

| Data | Availability | Granularity | Problem |
|---|---|---|---|
| Events/rules | Gamma | Historical | Rules can change; hash |
| Prices | CLOB `/prices-history` | 1m 7d; 5m 60d; 30m 90d; 3h/12h permanent | Probably mid, not bid/ask |
| Data API price history | Data API v2 | Similar | Verify windows |
| L2 books | WSS | Forward only | No public history |
| Trades | Data API/CLOB | Forward + historical | Gaps; does not rebuild the book |
| Settlements | Gamma/CLOB | Historical | Validate parser against outcomes |
| Forecast vintage | Open-Meteo Previous/Single Runs | 2024+ | Not all models; verify |

**Strategy:** backfill prices/trades/resolutions; forward collection of L2; official labels; model the spread when there is no L2.

**Historical coverage:** there are daily events since Jan-2025 (~22 months), but density is low in 2024/early 2025 (≈1 closed event in 2024 and ≈196 in 2026 in the sample). The backfill must handle slug changes. The weather model is trained with METAR/CLI independent of the venue; Polymarket is used for prices, execution and resolution validation. The Data API backfills of this window (`data_api_trades`, `data_api_activity`) are a **permanent research corpus and are never pruned**: a rolling retention window would delete the oldest months of a corpus that starts in January 2025, and the activity feed is wallet-anchored and capped (`--activity-wallets`), so a deleted row is not always recoverable by re-fetching.

## 7. Design implications

1. `SettlementSpec` per venue/station/date; versioned and tested parser.
2. Model separate from the engine; predictions as a data contract.
3. Thin strategy; separate risk manager; in-repo execution/fill engine (NautilusTrader was the original candidate).
4. Fees and microstructure at the center; net edge, not gross probability.
5. Point-in-time backtest; without historical L2, be conservative and document it. Train the weather model with METAR/CLI (independent of the venue), not only with Polymarket prices.
6. Self-learning with gates; do not promote on a single metric.
7. Start with 5 US stations as a **data baseline**, not for liquidity. The volume evidence shows no US advantage; the global market dominates and low-price brackets have high 24h vol but little depth.
8. Include the highest/lowest `statistic` in settlement; the global fallback is Weather Underground → lowest bracket, not Polymarket US's "last fair price".

## 8. Open questions

| ID | Question | How to resolve |
|---|---|---|
| Q1 | Is the real cutoff of each market local midnight, or is there trading afterwards? | Partial: trading after `endDate`/`end_date_iso` was confirmed; the operational cutoff remains a risk decision. Monitor `closed`/books |
| Q2 | Is settlement published with the first routine METAR, or does it wait for corrections? | Follow real resolutions, timestamps and revisions |
| Q3 | Does IEM capture METAR corrections? | Compare IEM vs official resolution; IEM does not cover international well |
| Q4 | Is `/prices-history` mid or last? | Compare with the live book at multiple instants |
| Q5 | Does the native loader load all weather instruments? | Partial: `PolymarketDataLoader` loaded one London bracket; the sweep of 188 events/2,068 brackets is pending |
| Q6 | Are fees/rebates applied as the doc says in weather? | Gamma returned empty fees; validate `PolymarketFeeModel` against real fills |
| Q7 | Does Open-Meteo Previous Runs cover all stations/lead times? | Coverage test |
| Q8 | Is there a commercial license for Open-Meteo? | Paid plan if the bot is commercial |
| Q9 | Is Polymarket US viable/legal for the operator? | Legal review |
| Q10 | Is capacity enough to justify the project? | Measure volume, depth and market impact |
| Q11 | Is the correct classification "only exclude SPECI lines"? | Confirmed against the global rule; keep the prefix filter |
| Q12 | Does the global WU → lowest bracket fallback apply equally to highest/lowest? | Verify in historical resolutions and in each event's rule |
| Q13 | Since when do `lowest` events exist, and is their coverage comparable to `highest`? | Test slugs by date and record first appearance/coverage |

## 9. Sources

### Polymarket

- Docs: [Markets & Events](https://docs.polymarket.com/concepts/markets-events)
- Docs: [Prices & Orderbook](https://docs.polymarket.com/concepts/prices-orderbook)
- Docs: [Fees](https://docs.polymarket.com/trading/fees)
- Docs: [Resolution](https://docs.polymarket.com/concepts/resolution)
- Docs: [NegRisk](https://docs.polymarket.com/concepts/neg-risk)
- Docs: [WSS Market Channel](https://docs.polymarket.com/developers/CLOB/websocket/market-channel)
- Docs: [Realtime Data](https://docs.polymarket.com/market-data/realtime-data)
- Docs: [Prices History](https://docs.polymarket.com/developers/CLOB/prices-history)
- Docs: [Data API](https://docs.polymarket.com/api-reference/data-api/overview)
- Docs: [Polymarket US Weather FAQs](https://docs.polymarket.us/faqs/weather-faqs)
- Docs: [Migrate to Protocol V2](https://docs.polymarket.com/migrate/polymarket-v2/overview)
- Resolution/station guide: [wethr.net/market-resolution](https://wethr.net/market-resolution)

### NautilusTrader

- Docs: [Polymarket integration](https://nautilustrader.io/docs/latest/integrations/polymarket/)
- Docs: [Backtesting](https://nautilustrader.io/docs/latest/concepts/backtesting/)
- Docs: [Instruments](https://nautilustrader.io/docs/latest/concepts/instruments/)
- Code: [Polymarket config](https://github.com/nautechsystems/nautilus_trader/blob/master/nautilus_trader/adapters/polymarket/config.py)
- Code: [Polymarket factories](https://github.com/nautechsystems/nautilus_trader/blob/master/nautilus_trader/adapters/polymarket/factories.py)
- PyPI: [nautilus_trader](https://pypi.org/project/nautilus_trader/)
- Releases: [GitHub releases](https://github.com/nautechsystems/nautilus_trader/releases)
- Release: [NautilusTrader 2.0.0rc9](https://github.com/nautechsystems/nautilus_trader/releases/tag/v2.0.0rc9)

### Meteorology

- [Aviation Weather Center API](https://aviationweather.gov/data/api/)
- [IEM ASOS archive](https://mesonet.agron.iastate.edu/request/download.phtml?network=ASOS)
- [NWS CLI](https://www.weather.gov/wrh/Climate)
- [HKO Daily Extract](https://www.hko.gov.hk/en/cis/dailyExtract.htm)
- [Open-Meteo Ensemble API](https://open-meteo.com/en/docs/ensemble-api)
- [Open-Meteo Historical Forecast](https://open-meteo.com/en/docs/historical-forecast-api)
- [Open-Meteo Previous Runs](https://open-meteo.com/en/docs/previous-runs-api)
- [Open-Meteo Single Runs](https://open-meteo.com/en/docs/single-runs-api)
- [NOAA NBM](https://vlab.noaa.gov/web/mdl/nbm)
- [NOAA HRRR](https://rapidrefresh.noaa.gov/hrrr/)
- [ECMWF Open Data](https://www.ecmwf.int/en/forecasts/datasets/open-data)

### Literature/repos

- Gneiting et al. (2005), [EMOS](https://journals.ametsoc.org/view/journals/mwre/133/5/mwr2904.1.xml)
- [ethanliii/kalshi-weather-edge](https://github.com/ethanliii/kalshi-weather-edge)
- [AryemanGuptaMathur/prediction-market-calibration](https://github.com/AryemanGuptaMathur/prediction-market-calibration)
