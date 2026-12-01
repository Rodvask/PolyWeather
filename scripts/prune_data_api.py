#!/usr/bin/env python
"""Prune historical Data API trades and activity outside the retention window.

``data_api_trades`` and ``data_api_activity`` are append-only backfills of the
public Data API v2. No decision or report path reads them: they correlate wallet
flow with resolved markets. Both tables are idempotent by ``row_hash`` and can
be fetched again by condition id (trades) or per wallet (activity), so the 730
day default keeps the documented historical market corpus (January 2025
onward) and bounds repeated backfills. Retention is by ``observed_at``, the
feed's block timestamp. The default is a dry run; rows are deleted only with
``--apply``, inside the shared retention advisory lock.

Example:
    .venv/bin/python scripts/prune_data_api.py --keep-days 730
    .venv/bin/python scripts/prune_data_api.py --keep-days 730 --apply
"""

from __future__ import annotations

from polyweather.storage.retention import get_spec, run_retention_cli

SPECS = (get_spec("data_api_trades"), get_spec("data_api_activity"))


def main(argv: list[str] | None = None) -> int:
    return run_retention_cli(SPECS, description=__doc__, argv=argv)


if __name__ == "__main__":
    raise SystemExit(main())
