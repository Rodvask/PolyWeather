#!/usr/bin/env python
"""Prune Gamma catalog vintages that nothing references.

``event_snapshots``/``market_snapshots`` are append-only: every changed event
projection creates a new vintage. ``record_market`` no longer re-inserts a
market whose stable projection did not change, but discovery churn still adds
vintages for events nobody ever priced or predicted. Retention keeps what
point-in-time research and the forward lock need:

* rows newer than the window (30 days, matching the ``book_snapshots`` window
  the reports join against);
* the newest vintage per market and per event — every ``latest`` reader;
* every market and event referenced by a ``bracket_predictions`` or
  ``shadow_decisions`` row, at any age, because replaying a prediction or a
  paper fill re-reads the catalog as of its own timestamp.

Market rows are pruned before event rows, and an event vintage is only removed
when it has no market rows left, so nothing is dropped from under a survivor.
The default is a dry run; rows are deleted only with ``--apply``, inside the
shared retention advisory lock.

Example:
    .venv/bin/python scripts/prune_catalog_snapshots.py --keep-days 30
    .venv/bin/python scripts/prune_catalog_snapshots.py --keep-days 30 --apply
"""

from __future__ import annotations

from polyweather.storage.retention import get_spec, run_retention_cli

# Market rows first: the event guard refuses to delete a vintage that still has
# a market row.
SPECS = (get_spec("market_snapshots"), get_spec("event_snapshots"))


def main(argv: list[str] | None = None) -> int:
    return run_retention_cli(SPECS, description=__doc__, argv=argv)


if __name__ == "__main__":
    raise SystemExit(main())
