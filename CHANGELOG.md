# Changelog

All notable changes to PolyWeather are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Application releases are independent of model artifact versions such as
`nowcast-gfs-15h-2026-11-09`; both are recorded in release notes when a release
changes the forward lock.

## [Unreleased]

### Added

- Unified `polyweather.target` for the complete paper/shadow automation, with
  `make status`, `make stop` and `make restart`; all units are `PartOf` the
  target so the control plane can be managed as one group.
- `make verify-units` and CI render the user units in an isolated XDG root and
  validate them with `systemd-analyze`.
- The installer migrates legacy per-unit boot symlinks to the target and
  restarts the target so changed unit files apply on upgrades.

### Fixed

- Timer units no longer `Requires=` their services, which made every service
  run immediately when the target started instead of waiting for its schedule.
- Labels refresh after each US regional day close (06:15/07:15/08:15 UTC) with
  08:45/09:15/09:45 retries; early labels are provisional. The forward score
  runs at 09:00 using the live AWC post-close routine METAR (refreshed by the
  score service itself), with 09:30/10:00 retries for IEM/label latency; it no
  longer treats a pre-confirmation label as final, and the old 08:30 score is
  retracted.
- The NWS CLI collector runs hourly. The scorer defaults to the latest
  settlement day complete in every shortlist timezone rather than UTC
  yesterday, avoiding a false degraded state before the Pacific day ends.
- `backfill_labels.py` and `backfill_iem.py` derive `--recent-days` from the
  current UTC date, not the host-local date, and label coverage requires
  routine temperatures within one hour of both local-day edges.

## [0.1.1] - 2026-11-11

### Fixed

- Ship the `polyweather.data` package (`gamma`, `clob`, `metar`, `wss`,
  `iem`, `nws_cli`, `forecasts`, `previous`) in the repository and source
  distributions. The runtime `/data/` ignore is now anchored to the repository
  root so it no longer masks package source.
- Pin Ruff's first-party package list so lint results do not depend on the
  interpreter or checkout layout.

## [0.1.0] - 2026-11-11

### Added

- Point-in-time Postgres schema and migrations for events, markets, books,
  quotes, trades, METAR, daily labels, forecasts, prices and predictions.
- Public-data collectors for Gamma, CLOB REST/WebSocket, Aviation Weather METAR,
  IEM archives, official NWS CLI products and Open-Meteo ensembles.
- Settlement-aware METAR parser, bracket normalization, station registry and
  catalog validation.
- Empirical residual baseline, GFS/ECMWF/ICON equal-weight ensemble, intraday
  METAR nowcast, isotonic calibration and persisted prediction artifacts.
- Walk-forward evaluation, closed-market benchmarks, calibration diagnostics and
  forward-lock audit/scoring workflow.
- Paper fills, shadow settlement, risk/preflight checks and a NautilusTrader
  L1/L2 replay/backtest harness.
- Systemd deployment units, collector loop, health checks, webhook alerts and
  operational runbooks.
- Research, architecture, model card, roadmap and station documentation.

### Notes

- This is a research and paper/shadow-trading release. It does not place live
  orders or require venue credentials.
- The pre-registered forward test starts on 2026-11-10; its manifest is
  `docs/forward-lock.json`.

[Unreleased]: https://github.com/Rodvask/PolyWeather/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/Rodvask/PolyWeather/releases/tag/v0.1.1
[0.1.0]: https://github.com/Rodvask/PolyWeather/releases/tag/v0.1.0
