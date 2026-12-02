#!/usr/bin/env python
"""Prune forward WSS trade rows outside the retention window.

``trade_ticks`` is append-only and has no natural end. Retention uses
``received_at`` like the quote and L2 pruners, so a delayed trade with an old
venue timestamp is kept for the full window after it was received. The 8-day
default is the ``quote_ticks`` window: the execution-style report reads both
tables in the same time range, so retaining trades longer than quotes would not
serve any reader. Predictions, labels, paper/shadow rows and aggregates are
separate tables and are not affected. The default is a dry run; rows are
deleted only with ``--apply``, inside the shared retention advisory lock.

Example:
    .venv/bin/python scripts/prune_trade_ticks.py --keep-days 8
    .venv/bin/python scripts/prune_trade_ticks.py --keep-days 8 --apply
"""

from __future__ import annotations

from polyweather.storage.retention import get_spec, run_retention_cli

SPEC = get_spec("trade_ticks")


def main(argv: list[str] | None = None) -> int:
    return run_retention_cli([SPEC], description=__doc__, argv=argv)


if __name__ == "__main__":
    raise SystemExit(main())
