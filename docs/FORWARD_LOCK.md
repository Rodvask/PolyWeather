# Forward test lock

Pre-registered record of the blind holdout. Each epoch is generated before any
settled label exists for targets on or after its `forward_start`.

## Active epoch: 2026-12-06

- **Forward start:** 2026-12-06
- **Decision cutoff:** 15:00 local station time + 15 min grace
- **Selection:** one eligible snapshot per `(model_version, target_date, lead_days, station)`;
  the one with the highest `as_of`, tie-break by `run_id`
- **Primary metric:** nowcast@15; the ensemble refresh is secondary/diagnostic.
- **Manifest:** `docs/forward-lock-2026-12-06.json`
- **SHA-256 of the manifest:** `4cf8bf5e514e0e2891d9aa6158b26a05e6d51c98ecd21e0309b9684dcadc4284`
- **Registered:** 2026-12-05T21:48:21Z, before any 2026-12-06 outcome existed
  (`forward_epoch.py` refuses a start with settled labels; labels stopped at 2026-12-04).

| Role | Version | Data cutoff | Artifact SHA |
|---|---|---|---|
| primary | `nowcast-15-2026-12-04-gfs_seamless-lead1` | 2026-12-04 | `34d523125035…` |
| secondary | `ensemble-equal-weight-refresh-2026-12-04-lead1` | 2026-12-04 | `b2cb4a4b8ef8…` |
| secondary | `ensemble-equal-weight-refresh-2026-12-04-lead2` | 2026-12-04 | `9e5297b89f91…` |

Epoch 3 freezes the models in current daily use (cutoff 2026-12-04, same
families and nowcast@15 rule as epoch 2), not the 24-day-old epoch-2 artifacts.
Epoch 2 lost its 2026-11-14→2026-12-01 predictions when the Postgres volume was
recreated on 2026-12-01 (no backup existed), so `forward_audit` reported 180
`MISSING_PAIR` rows it could never recover. Those targets are not regenerated:
a run created now would carry today's `as_of` and fail the decision cutoff.
2026-12-02→05 are excluded too, because their outcomes were already settled or
observable at registration. Artifact paths are the container paths
(`/app/artifacts/models/…`) used by the Docker runtime and the registry.

## Closed epoch: 2026-11-14

Manifest `docs/forward-lock-2026-11-14.json` (SHA `4019cc34464a…`), same
models. Closed on 2026-12-05 after the volume loss above; its pre-reset scored
sample (n_market=194, skill −0.281 vs market) is history, not part of epoch 3.
The older 2026-11-10 epoch remains in `docs/forward-lock.json`.

## Locked result: target 2026-11-14

`scripts/audit_forward_predictions.py` found 24 ladders, 0 invalid, 0 late or
snapshot runs, and the locked primary covering the five stations × highest/lowest.
`scripts/evaluate_predictions.py --forward-lock docs/forward-lock-2026-11-14.json
--aggregate` scored the settled target:

| Role | n | Brier | Log loss | ECE | Slope | Top-1 | Market n | Market Brier | Skill |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| primary nowcast@15 | 110 | 0.00200 | 0.0183 | 0.0172 | 13.16 | 1.000 | 22 | 0.0341 | +0.894 |
| secondary ensemble | 110 | 0.07368 | 0.2354 | 0.0511 | 1.108 | 0.200 | 52 | 0.0966 | −0.0949 |

This is one target day and is **exploratory, not validation**; no model is
promoted. The primary's 0.00200 is over 110 predictions (five station runs,
22 each), not a market win: on the 22 rows with market quotes its Brier is
0.00361 vs market 0.0341, and the aggregate slope 13.16 is outside 0.85–1.15.
The secondary's 0.07368 is also not a market win: on 52 overlapping rows its
model Brier is 0.10578 vs market 0.09661, skill −0.0949. The epoch remains open
and the next targets accumulate under the same manifest; do not promote or
treat the headline Brier as market edge.

## Rules

```bash
.venv/bin/python scripts/forward_epoch.py \
  --start 2026-12-06 \
  --primary-version nowcast-15-2026-12-04-gfs_seamless-lead1 \
  --secondary-version ensemble-equal-weight-refresh-2026-12-04-lead1 \
  --secondary-version ensemble-equal-weight-refresh-2026-12-04-lead2
.venv/bin/python scripts/evaluate_predictions.py \
  --forward-only --forward-lock docs/forward-lock-2026-12-06.json --aggregate
```

`forward_epoch.py` refuses to register if any settled label exists on or after
`--start`, if a selected artifact is missing or its SHA does not match the model
registry, or if a model's `data_cutoff` is not before the epoch start. Its
default output is `docs/forward-lock-<start>.json`; it also refuses to
overwrite an existing manifest unless `--force` is supplied.

`evaluate_predictions --forward-lock` re-checks the SHAs and discards any
version not in the lock. A manifest is immutable once outcomes exist; a broken
holdout is closed by registering a **new** epoch, never by editing the old one.

For automation, `evaluate_predictions --json` returns an object with `status`,
per-run metrics (including `station_id` and `calibration_slope`), aggregates,
per-aggregate 10-bin `reliability`, and discard counters; it does not print
additional text.
A single outcome class leaves `calibration_slope` as `null`; near-separation can
produce a very large finite slope, so read it with the reliability table.
`status=no_settled_predictions` means that no persisted prediction of the
target has yet been joined to a settled label; it does not imply an evaluator
failure.

### Model-market blend rule

A production or challenger blend track must be pre-registered before its first
forward target. The weight is fixed from the pre-holdout benchmark (the current
reference is **0.5**, not selected on epoch 2), with its manifest version/SHA and
model inputs recorded. Never choose, retune or compare weights on 2026-11-14→18
or any later settled test target; a blend that needs test-set tuning is not a
valid forward candidate. Until such a manifest exists, the blend remains
diagnostic only.

Before scoring, `scripts/audit_forward_predictions.py` replicates the lock, the
local decision cutoff and the selection of the latest snapshot per
`(model_version,target,lead,station)`. It verifies unique labels, probability
sum ±0.01 and coverage of the five stations **× highest/lowest** for the
primary. It defaults its start date to the lock's `forward_start`; explicit
`--start` is still supported. With `--record-health` it writes
`data_health.forward_audit` (`ok`/`degraded`); the timer
`polyweather-forward-audit.timer` runs it every 15 min.

## Live and blind tracks

The daily refresh retrains the nowcast artifact with labels observed after
`forward_start`, so its version changes and cannot be the locked primary. From
2026-11-14 `scripts/nowcast_intraday.py` persists two tracks at each station
cutoff: the newest eligible artifact with shadow fills (live paper path) and the
lock's `primary_model_version` without fills (blind evaluation path). The lock
file is not modified by the scheduler. `--no-forward-lock` disables the second
track. The systemd units point at the active epoch manifest.

### Challenger track (not a lock version)

`scripts/nowcast_intraday.py --challenger-floor 0.001` adds a third, opt-in
track derived from the live artifact it is already running for the target: the
same residual groups and the same `data_cutoff`, with the ladder built as
`p_i = max(c_i/N, 1e-3) / sum_j max(c_j/N, 1e-3)` and no Laplace pseudo-count.
It is written as its own artifact and registered as its own `model_version`
(`<live version>-floor1e-3`) in its own family `metar_nowcast_epsilon_floor`, so
it can never be selected as the live nowcast artifact, as the locked primary,
or as a champion of the production nowcast scope. Its runs persist without
shadow fills.

The lock is untouched: the challenger is not in any
`docs/forward-lock-*.json`, `--forward-lock` still selects only the manifest
versions, and `evaluate_predictions --forward-lock` discards the challenger
rows. Because its `data_cutoff` is inherited from a live artifact selected with
`data_cutoff < target_date`, every scored challenger target is strictly after
its fit window. Score it with `challenger_weekly.py` (it discovers the new
scope from `model_versions.config->>lead_days`) or
`scripts/evaluate_predictions.py --aggregate`; no promotion path exists for
this track in v1.

The flag is off by default in the script, and the deployment enables it: both
`docker/crontab`'s every-10-minute nowcast job and
`deploy/systemd/polyweather-nowcast.service` pass `--challenger-floor 0.001`, so
the challenger track is persisted in either runtime until that flag is removed
(see `docs/DEPLOYMENT.md`). Each challenger version carries the cutoff of the
live artifact it was derived from and changes when that artifact changes, so
read it as a same-day paired comparison against the live run (the two ladders
differ only by the floor) rather than as one long-lived version;
`challenger_weekly.py` scores it per version like every other scope.

## Closed epoch: 2026-11-10

The first epoch started 2026-11-10 and was closed on 2026-11-14 without editing
its manifest. It has no eligible locked-primary run for target 2026-11-13: the
scheduler had already switched to the newer nowcast artifact, and the locked
version was not persisted before that station's grace window closed. That gap
cannot be reconstructed point-in-time from inactive catalogs. The 2026-11-10
through 2026-11-13 predictions remain in the database and the old manifest
remains available, but they are not part of the active epoch.
