#!/usr/bin/env python
"""Prune REST book snapshots outside the retention window.

``book_snapshots`` keeps the 5-minute REST ``/book`` polling archive and grows
with tokens × polls per day. Paper/shadow fills, markouts, reconcile and the
liquidity/capacity/execution/forward reports read it at a stored point in time,
so retention is by ``observed_at`` and never deletes a row that is still the
answer to a point-in-time question:

* a row a ``shadow_decisions`` paper row used (``book_observed_at``) is kept;
* a row a ``bracket_predictions`` market price used
  (``market_price_observed_at``) is kept;
* the newest row per token is kept, so ``latest_book``/``latest_book_quote``
  without a cutoff keep working for a market whose data stopped.

The 30-day default covers the report range, the 8-day markout/quote window and
the current forward epoch. The default is a dry run; rows are deleted only with
``--apply``, inside the shared retention advisory lock.

Example:
    .venv/bin/python scripts/prune_book_snapshots.py --keep-days 30
    .venv/bin/python scripts/prune_book_snapshots.py --keep-days 30 --apply
"""

from __future__ import annotations

from polyweather.storage.retention import get_spec, run_retention_cli

SPEC = get_spec("book_snapshots")


def main(argv: list[str] | None = None) -> int:
    return run_retention_cli([SPEC], description=__doc__, argv=argv)


if __name__ == "__main__":
    raise SystemExit(main())
