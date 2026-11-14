# Forward test lock

Pre-registered record of the blind holdout. It was generated before any settled
labels existed for targets ≥ 2026-11-10.

- **Forward start:** 2026-11-10
- **Decision cutoff:** 15:00 local station time + 15 min grace
- **Selection:** one eligible snapshot per `(model_version, target_date, lead_days, station)`;
  the one with the highest `as_of`, tie-break by `run_id`
- **Primary metric:** nowcast@15; ensemble refresh and baseline are secondary/diagnostic. The scheduler scans `[15:00, 21:00)` local, but only persists if `as_of <= 15:00 + 15 min`; a late tick without an eligible run leaves health `degraded` and fails the cycle; a later heartbeat with no stations due preserves that state until a cycle with an eligible run recovers it. The scorer applies the same grace, so the review window does not widen eligibility.
- **Manifest:** `docs/forward-lock.json` (versioned)
- **SHA-256 of the manifest:** `54355a47c6dcc4b0f0a1ba2a2c515228a853320d1da6ba87aecce6025f2033e3`

| Role | Version | Data cutoff | Artifact SHA |
|---|---|---|---|
| primary | `nowcast-gfs-15h-2026-11-09` | 2026-11-09 | `658ab1f4be7d…` |
| secondary | `ensemble-equal-weight-2026-11-09` | 2026-11-09 | `aa212f78ce79…` |
| secondary | `ensemble-equal-weight-2026-11-09-lead2` | 2026-11-09 | `a40104bafee9…` |
| secondary | `ensemble-equal-weight-refresh-2026-11-09-lead1` | 2026-11-09 | `e1843af4f042…` |
| secondary | `ensemble-equal-weight-refresh-2026-11-09-lead2` | 2026-11-09 | `84ded84e9b3a…` |
| secondary | `ensemble-equal-weight-refresh-2026-11-09-lead3` | 2026-11-09 | `48de6af6e43a…` |
| secondary | `residual-baseline-2026-11-09` | 2026-11-09 | `e1c8006d8bac…` |
| secondary | `residual-baseline-2026-11-09-lead2` | 2026-11-09 | `9bdbf8eb96e2…` |

## Rules

```bash
.venv/bin/python scripts/build_forward_lock.py
.venv/bin/python scripts/evaluate_predictions.py \
  --start 2026-11-10 --forward-only \
  --forward-lock docs/forward-lock.json --aggregate
```

`build_forward_lock.py` verifies that every artifact exists and that its SHA
matches `model_versions`; `evaluate_predictions --forward-lock` re-checks the
SHAs and discards any version not in the lock. The manifest must not be replaced
after holdout outcomes appear; `--force` exists only to correct the lock before
that date.

For automation, `evaluate_predictions --json` returns an object with `status`,
per-run metrics (including `calibration_slope`), aggregates, per-aggregate
10-bin `reliability`, and discard counters; it does not print additional text.
A single outcome class leaves `calibration_slope` as `null`; near-separation can
produce a very large finite slope, so read it with the reliability table.
`status=no_settled_predictions` means that no persisted prediction of the
target has yet been joined to a settled label; it does not imply an evaluator
failure.

Before scoring, `scripts/audit_forward_predictions.py` replicates the lock, the
local decision cutoff and the selection of the latest snapshot per
`(model_version,target,lead,station)`. It verifies unique labels, probability
sum ±0.01 and coverage of the five stations **× highest/lowest** for the
primary. The current pass (2026-11-10→11) gave **54 eligible ladders, 0 invalid,
0 stations and 0 missing pairs**; 11 redundant snapshots were left out, as in the
scorer. The check is fail-closed per station and per date: it walks all the
targets of the range; once the local cutoff has passed, the absence of any
eligible primary ladder is an error, even if the date has no row at all.
`--now` allows auditing a future instant without waiting for the clock. With
`--record-health` it writes `data_health.forward_audit` (`ok`/`degraded`); the
timer `polyweather-forward-audit.timer` runs it every 15 min.

## Live and blind tracks

The daily refresh retrains the nowcast artifact with labels observed after
`forward_start`, so its version changes and cannot be the locked primary. From
2026-11-14 `scripts/nowcast_intraday.py` persists two tracks at each station
cutoff: the newest eligible artifact with shadow fills (live paper path) and the
lock's `primary_model_version` without fills (blind evaluation path). The lock
file is not modified by the scheduler. `--no-forward-lock` disables the second
track.

## Known gap

No eligible locked-primary run exists for target 2026-11-13: the scheduler had
already switched to `nowcast-15-2026-11-12-gfs_seamless-lead1`, and the locked
version was not persisted before that station's grace window closed. The gap
cannot be reconstructed point-in-time from inactive catalogs. Until a new
forward epoch is explicitly registered, `audit_forward_predictions.py` will keep
reporting 2026-11-13 as missing and `data_health.forward_audit` will stay
`degraded`; the dual track prevents new gaps but does not fill this one.
