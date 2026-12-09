# Stations and settlement rules

The registry lives in `src/polyweather/domain/stations.py`. `station_id`
(`polymarket:KLGA`) is the stable internal ID and `icao` is the data key.

## Trading stations

`trading_stations()` returns every station that meets all three conditions:

- the venue is Polymarket.com (`Venue.POLYMARKET_GLOBAL`),
- `active=True`,
- `source=metar_routine`.

The engine (`ENGINE_STATIONS` narrows it by ICAO), the WSS recorder and the IEM
backfill all use this set.

- **Excluded:** Hong Kong (HKO), because it settles on HKO CLMMAXT rather than
  METAR. Polymarket US (NWS CLI) and inactive stations (e.g. Jinan, Zhengzhou)
  are excluded too.
- **Denver:** KDEN is the default station for the city slug. When an event's
  `resolutionSource` names another registered station (e.g. KBKF, Buckley SFB),
  that station is used instead. The `resolutionSource` always overrides the
  registry default.
- **Units:** US stations settle in °F with 2 °F brackets; international stations
  settle in °C with 1 °C brackets. The unit belongs to the contract, not to the
  observation.

## Settlement rule (Polymarket.com)

The daily high is the maximum over the routine METARs of one local day (IANA
timezone, DST included).

- Lines starting with `SPECI` are excluded.
- Use the T-group tenths when present, otherwise the integer in the body.
- Convert to the contract unit first, then round half-up (−8.5 → −8).
- Brackets are `[low−0.5, high+0.5)`.
- Corrected METARs can change the value.
- Positions are settled from the Polymarket resolution, not from the engine's
  own estimate.

## Common traps

- **Station choice:** NYC = KLGA (not KNYC); Chicago = KORD; Dallas = KDAL;
  Houston = KHOU; Paris = LFPB; London = EGLC; Istanbul = LTFM.
- **End dates:** `endDate` is not a trading cutoff.
- **New station checklist:** confirm the ICAO, timezone, `slug_city`, unit,
  bracket width and `resolutionSource` against a real Gamma event. Then
  backfill METAR (`scripts/backfill_iem.py --stations ICAO --start ...`) so the
  rise model has analogs.
