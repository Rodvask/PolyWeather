# Stations and settlement rules — PolyWeather

> Operational registry. The list is validated against Gamma when events are discovered; a station may exist in the guide without having an active market. The internal `station_id` is stable; the ICAO is the data key.

## 1. How to read the registry

| Field | Meaning |
|---|---|
| `station_id` | Stable internal ID (`polymarket:KLGA`) |
| `icao` | METAR station code |
| `timezone` | IANA (`America/New_York`), not a fixed offset |
| `unit` | Unit of the **contract**, not of the observation |
| `bracket_width` | Bracket width in the contract unit |
| `source` | `metar_routine`, `nws_cli`, `hko` |
| `active` | Whether Gamma has current markets |
| `notes` | Traps/checks |

**Rule:** the parser converts the observation to the contract unit and rounds half-up before assigning the bracket. The raw temperature is not compared against the label.

## 2. Polymarket.com — METAR stations

The public guide lists ~48 METAR stations plus Hong Kong Observatory. The registry has **52 global stations** (51 METAR + HKO). The current/future probe of 2026-11-10 found **188 events across 49 city slugs**: 11 US + 37 international METAR + HKO. Jinan and Zhengzhou had no current/future event and remain `active=False`; the rest are validated against Gamma.

### 2.1 United States (°F, 2 °F brackets)

| City | ICAO | Timezone | Unit | Bracket | Notes |
|---|---|---|---|---|---|
| Atlanta | KATL | America/New_York | °F | 2 | Hartsfield-Jackson |
| Austin | KAUS | America/Chicago | °F | 2 | Austin-Bergstrom |
| Chicago | KORD | America/Chicago | °F | 2 | **O'Hare**, not Midway |
| Dallas | KDAL | America/Chicago | °F | 2 | **Love Field**, not DFW |
| Denver | KDEN | America/Denver | °F | 2 | Default Denver station; normal events resolve here |
| Denver (Buckley SFB) | KBKF | America/Denver | °F | 2 | Settlement station for events whose `resolutionSource` is KBKF (e.g. highest 2026-10-04→22); registered/backfilled for research, not in the 5-station production shortlist |
| Houston | KHOU | America/Chicago | °F | 2 | **Hobby**, not IAH |
| Los Angeles | KLAX | America/Los_Angeles | °F | 2 | LAX |
| Miami | KMIA | America/New_York | °F | 2 | MIA |
| New York | KLGA | America/New_York | °F | 2 | **LaGuardia**, not Central Park |
| San Francisco | KSFO | America/Los_Angeles | °F | 2 | SFO |
| Seattle | KSEA | America/Los_Angeles | °F | 2 | SEA-TAC |

### 2.2 International (°C, 1 °C brackets)

| City | ICAO | Timezone | Unit | Bracket | Notes |
|---|---|---|---|---|---|
| Amsterdam | EHAM | Europe/Amsterdam | °C | 1 | Schiphol |
| Ankara | LTAC | Europe/Istanbul | °C | 1 | Esenboğa |
| Beijing | ZBAA | Asia/Shanghai | °C | 1 | Capital |
| Buenos Aires | SAEZ | America/Argentina/Buenos_Aires | °C | 1 | Ezeiza |
| Busan | RKPK | Asia/Seoul | °C | 1 | Gimhae |
| Cape Town | FACT | Africa/Johannesburg | °C | 1 | Cape Town Intl |
| Chengdu | ZUUU | Asia/Shanghai | °C | 1 | Shuangliu |
| Chongqing | ZUCK | Asia/Shanghai | °C | 1 | Jiangbei |
| Guangzhou | ZGGG | Asia/Shanghai | °C | 1 | Baiyun |
| Helsinki | EFHK | Europe/Helsinki | °C | 1 | Vantaa |
| Istanbul | LTFM | Europe/Istanbul | °C | 1 | **New airport**, not IST/Atatürk |
| Jeddah | OEJN | Asia/Riyadh | °C | 1 | King Abdulaziz |
| Jinan | ZSJN | Asia/Shanghai | °C | 1 | Yaoqiang; no current/future event (inactive) |
| Karachi | OPKC | Asia/Karachi | °C | 1 | Jinnah |
| Kuala Lumpur | WMKK | Asia/Kuala_Lumpur | °C | 1 | KLIA |
| London | EGLC | Europe/London | °C | 1 | **London City**, not Heathrow |
| Lucknow | VILK | Asia/Kolkata | °C | 1 | Chaudhary Charan Singh |
| Madrid | LEMD | Europe/Madrid | °C | 1 | Barajas |
| Manila | RPLL | Asia/Manila | °C | 1 | NAIA |
| Mexico City | MMMX | America/Mexico_City | °C | 1 | Benito Juárez; no recent DST |
| Milan | LIMC | Europe/Rome | °C | 1 | Malpensa |
| Moscow | UUWW | Europe/Moscow | °C | 1 | Vnukovo |
| Munich | EDDM | Europe/Berlin | °C | 1 | Franz Josef Strauss |
| Panama City | MPMG | America/Panama | °C | 1 | Marcos A. Gelabert |
| Paris | LFPB | Europe/Paris | °C | 1 | **Le Bourget**, not CDG |
| Qingdao | ZSQD | Asia/Shanghai | °C | 1 | Jiaodong |
| São Paulo | SBGR | America/Sao_Paulo | °C | 1 | Guarulhos |
| Seoul | RKSI | Asia/Seoul | °C | 1 | Incheon |
| Shanghai | ZSPD | Asia/Shanghai | °C | 1 | Pudong |
| Shenzhen | ZGSZ | Asia/Shanghai | °C | 1 | Bao'an |
| Singapore | WSSS | Asia/Singapore | °C | 1 | Changi |
| Taipei | RCSS | Asia/Taipei | °C | 1 | Songshan |
| Tel Aviv | LLBG | Asia/Jerusalem | °C | 1 | Ben Gurion |
| Tokyo | RJTT | Asia/Tokyo | °C | 1 | Haneda |
| Toronto | CYYZ | America/Toronto | °C | 1 | Pearson |
| Warsaw | EPWA | Europe/Warsaw | °C | 1 | Chopin |
| Wellington | NZWN | Pacific/Auckland | °C | 1 | Wellington Intl |
| Wuhan | ZHHH | Asia/Shanghai | °C | 1 | Tianhe |
| Zhengzhou | ZHCC | Asia/Shanghai | °C | 1 | Xinzheng; no current/future event (inactive) |

### 2.3 Hong Kong (special case)

| City | Station | Timezone | Unit | Bracket | Notes |
|---|---|---|---|---|---|
| Hong Kong | HKO (Hong Kong Observatory) | Asia/Hong_Kong | °C | 1 (verify) | **Not METAR**; HKO CLMMAXT; reports 0.1 °C |
| Hong Kong | VHHH (Hong Kong Intl) | Asia/Hong_Kong | °C | 1 | Legacy/verify; do not use for the HKO contract |

**Rule:** for Hong Kong, `SettlementSpec.source = hko`; the METAR parser does not apply. Verify the exact bracket (the guide mentions 0.1 °C in the observation; the ladder may be 1 °C).

### 2.4 Inactive/legacy stations

| City | ICAO | Status | Note |
|---|---|---|---|
| Jinan | ZSJN | Inactive in the current/future probe | Registry keeps history; reactivate if Gamma creates an event |
| Zhengzhou | ZHCC | Inactive in the current/future probe | Volume 0 in the probe; no new event |
| Hong Kong Intl | VHHH | Legacy | The contract uses HKO |

## 3. Polymarket US — 5 cities

| City | Station | Source | Unit | Bracket | Notes |
|---|---|---|---|---|---|
| New York | KNYC (Central Park) | NWS CLI | °F | 2 | **Not KLGA** |
| Chicago | KMDW (Midway) | NWS CLI | °F | 2 | **Not O'Hare** |
| San Francisco | KSFO | NWS CLI | °F | 2 | SFO |
| Miami | KMIA | NWS CLI | °F | 2 | MIA |
| Los Angeles | KLAX | NWS CLI | °F | 2 | LAX |

- Day in **local standard time** (LST), not local time with DST.
- Settlement 8:00 AM ET the following day; possible delay to 11:00 AM ET.
- If there is no data in a week, last fair market price.
- Do not reuse the Polymarket.com parser.

## 4. Initial shortlist (v1)

Probe 2026-11-10: 188 current/future events and 2,068 brackets across 49 city slugs (11 US + 37 international + HKO); the registry has 52 global stations (KBKF added for the Denver settlement exception). The 24 h volume is noisy and not comparable across venues.

### 4.1 Volume evidence

| Group | Top 24h (USD) | Reading |
|---|---|---|
| Global (Polymarket.com) | London ~37.3k; LAX ~26.6k; Hong Kong ~25.7k; Miami ~24.0k; Atlanta ~21.9k; NYC ~21.4k | The global market has more volume than the US one; London/HK lead |
| US (Polymarket US) | KLAX ~30.6k; KHOU ~25.6k; KDEN ~20.0k; KSEA ~17.4k; KMIA ~15.1k; KATL ~14.9k; KLGA ~13.0k; KORD ~10.9k | LAX/HOU dominate; the rest are more similar |

**Conclusion:** shortlist v1 is **not** "the 5 with the highest volume". It is a data decision: it starts with the US because METAR/NBM/HRRR backfill is resolvable; the 5 are chosen for US volume + regime diversity.

### 4.2 v1 selection

| Station | US 24h volume | Liquidity | V1? | Reason |
|---|---:|---:|---|---|
| KLAX | ~30,624 | ~39,803 | Yes | Highest US volume; marine regime |
| KHOU | ~25,589 | ~58,068 | Yes | Gulf; high liquidity |
| KDEN | ~19,980 | ~45,668 | Yes | Front/altitude; third volume |
| KSEA | ~17,394 | ~52,335 | Yes | Marine; fourth volume |
| KMIA | ~15,126 | ~98,998 | Yes | Sub-tropical; fifth volume and high liquidity |
| KATL | ~14,881 | ~81,657 | No (next) | Southeast; good liquidity |
| KLGA | ~12,956 | ~71,081 | No (next) | Continental; high liquidity |
| KORD | ~10,891 | ~77,314 | No (next) | Continental; good liquidity |
| KDAL | ~16,039 | ~58,871 | No (next) | Texas; correlation with KHOU |
| London (global) | ~37,300 | n/a | No (G3/phase 6) | Highest global volume; international backfill and °C pending |
| Hong Kong (global) | ~25,664 | ~82,775 | No (phase 6) | HKO special |

**Note:** these 5 are a starting hypothesis, not a final decision; they were chosen for diverse regimes and US data. The 30-day validation gives 5/5 ≥$10k/day (LA ~$39.0k, HOU ~$35.8k, DEN ~$30.5k, SEA ~$30.1k, MIA ~$45.2k); NYC (~$57.5k) and Atlanta (~$35.3k) have more volume and are rotation candidates. A snapshot of 2026-11-10 gives a median spread ≤5¢ in 5/5 (LA 1.70¢, HOU 1.95¢, DEN 0.60¢, SEA 0.60¢, MIA 1.30¢), but it still needs to be repeated over multiple days before allocating capital. London/HK are G3 candidates once the international backfill is resolved.

**Expansion criterion:** a new station enters if it has ≥$10k/day of volume measured over 30 days, a median spread ≤5¢, sufficient depth and validated forecast/METAR data. G2/G3 are run per station before allocating capital.

## 5. Rules matrix

| Venue | Source | Day | Unit | SPECI | Statistic | Fallback | Notes |
|---|---|---|---|---|---|---|---|
| Polymarket.com | Routine METAR (AWC) | Local, DST | °C/°F | Only `SPECI` lines excluded | `max` or `min` depending on the event | Weather Underground → lowest bracket | T group/decimals |
| Polymarket US | NWS CLI | LST | °F/°C | Not applicable | CLI (high/low) | Last fair price | 5 cities |
| HKO | HKO CLMMAXT | Local | °C | Not applicable | Daily maximum | Per HKO | 0.1 °C |

## 6. Settlement traps

1. **Wrong station.** NYC = KLGA, not KNYC; Chicago = KORD, not KMDW; Paris = LFPB, not CDG; London = EGLC, not LHR; Denver 2026-10-04→22 = **KBKF**, not KDEN.
2. **SPECI.** Only lines that start with `SPECI` are excluded; a line without the prefix counts as routine. Weather Underground/CLI may include SPECI.
3. **T group vs body.** If there is a `T` group, use tenths; if not, the integer from the body. Do not mix them.
4. **Rounding.** Half-up, not banker's rounding. Negatives: -8.5 → -8.
5. **Unit.** Convert before rounding; do not round °C and then convert.
6. **Local day/DST.** Use IANA; the day may last 23/25 h. For Polymarket US, LST (without DST).
7. **Corrections.** A corrected METAR can change the result; wait for the next day's routine report. The correction is not a SPECI.
8. **`endDate`/`end_date_iso`.** They are not a cutoff; they may be UTC noon/midnight before the market stops accepting orders. The cutoff is a risk decision.
9. **Bracket edges.** The interval is `[low-0.5, high+0.5)` with the numbers from the label; for a range `54-55°F` it is `[53.5,55.5)`, width 2; for a single `55°F`, `[54.5,55.5)`, width 1. An exact value at `0.5` goes up to the upper bracket.
10. **Statistic.** Do not assume maximum: `lowest` events use the minimum of the routine observations. The global fallback is Weather Underground and then the lowest bracket; the "last fair price" is from Polymarket US.
11. **HKO.** Do not use METAR; the contract uses HKO.
12. **Rule change.** Store `rule_hash`; if it changes, pause and review. The hash detects a description change but does **not** reassign `station_id`: additionally validate that the `resolutionSource` station matches the one in the registry; if not, exclude the event.
13. **Renamed/closed station.** Verify continuity (e.g., Denver went from KBKF to KDEN; Istanbul).

## 7. Parser test vectors

### 7.1 METAR with T group

```
METAR KLGA 092351Z 30017G28KT 10SM FEW060 13/03 A2994 RMK AO2 SLP137 T01280028 10150 20128
```

- `T01280028` → 12.8 °C; this is the value the settlement uses.
- Group 4 `10150 20128` → max 15.0 °C / min 12.8 °C from the last 6 h; **not used** for the observation-based settlement.
- Settlement for that report → 12.8 °C → 55.04 °F → 55 °F; 15.0 °C only counts if another routine report reports it as its temperature.

### 7.2 METAR without T group

```
METAR EGLC 092350Z AUTO 25008KT 9999 NCD 07/06 Q1013
```

- 7 °C → bracket 7 °C (half-up 7.0)

### 7.3 Negatives

```
METAR UUWW 092330Z 20003MPS 9999 BKN020 01/M02 Q1018 R24L/000070 NOSIG
```

- 1 °C; dewpoint -2 °C (does not affect the settlement)

```
METAR ... M11/M17 ...
```

- -11 °C

```
... T10171022 ...
```

- -1.7 °C

### 7.4 Rounding

| Input | Result |
|---|---|
| 13.9 °C | 14 °C |
| 16.5 °C | 17 °C |
| -8.5 °C | -8 °C |
| 18.3 °C | 64.94 °F → 65 °F |
| 17.8 °C | 64.04 °F → 64 °F |

### 7.5 SPECI

```
SPECI KLGA 091200Z ... 16/10 ...
METAR KLGA 091151Z ... 15/09 ...
```

- If the only 16 °C is in a SPECI, it does not count; the settlement uses 15 °C (if it is the routine maximum).

### 7.6 HKO

- CLMMAXT CSV: daily maximum with 0.1 °C; apply half-up if the contract is an integer.
- Do not use METAR VHHH for the HKO contract.
- `scripts/backfill_hko.py` fetches finalized monthly `CLMMAXT`/`CLMMINT`
  (`completeness=C` only) and writes `source=hko` labels. The current month is
  unpublished (headers only), so this is historical backfill; 2026-09 yielded
  60 labels and reran with 0 inserts.

## 8. Registry schema

```python
@dataclass(frozen=True)
class StationSpec:
    venue: Venue
    station_id: str  # "polymarket:KLGA"
    icao: str  # "KLGA"
    name: str
    city: str
    slug_city: str  # "nyc", "los-angeles", "hong-kong"
    timezone: str  # "America/New_York"
    unit: Unit  # "F" | "C"
    bracket_width: Decimal  # 2 | 1
    source: SettlementSource  # "metar_routine" | "nws_cli" | "hko"
    active: bool = True
```

Rules:

- `station_id` does not change even if the ICAO is replaced; it is versioned.
- `unit` and `bracket_width` belong to the contract, not to the observation.
- `active` is updated when events are discovered; the history is stored in the DB, not in the registry.
- `rule_hash` is stored per market, not per station.
- `slug_city` is the canonical string of the Gamma slug; it is not derived from the name by hand.
- `country`, `active_from`, `active_to` and `notes` live in the catalogue DB, not in the minimal dataclass.

## 9. Checklist for adding a station

- [ ] Confirm ICAO, city and IANA timezone.
- [ ] Confirm `slug_city` against a real Gamma event.
- [ ] Confirm unit and bracket width in the contract.
- [ ] Confirm source (METAR/CLI/HKO), `resolutionSource` and day rule.
- [ ] Confirm whether the event is `highest` or `lowest`.
- [ ] Download ≥1 year of METAR/CLI/HKO and validate the parser.
- [ ] Validate against ≥20 official resolutions; store snapshot/hash.
- [ ] Verify liquidity (≥$10k/day over 30 days, spread ≤5¢, depth).
- [ ] Verify forecast (NBM/HRRR/ECMWF/GFS) and coverage.
- [ ] Add to `STATIONS.md` and golden tests.
- [ ] Run G2/G3 per station before capital.
