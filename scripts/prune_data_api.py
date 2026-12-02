#!/usr/bin/env python
"""Historical Data API feeds are a permanent research corpus; nothing is pruned.

``data_api_trades`` and ``data_api_activity`` are append-only backfills of the
public Data API v2 that correlate wallet flow with resolved markets. The
documented historical corpus (``docs/RESEARCH.md``) starts in January 2025, so a
rolling window would already be deleting its oldest months and would fight the
per-condition backfills in ``scripts/backfill_data_api.py``. Only that script
writes the tables and no scheduler runs it, so their growth is not material.

This entry point is kept only as a guard: an installation that still has the
old ``polyweather-prune.service`` line or crontab row fails visibly and deletes
nothing instead of quietly shortening the corpus. It never opens a connection.
Retention of the other append-only tables lives in
:mod:`polyweather.storage.retention`.
"""

from __future__ import annotations

import sys

TABLES = ("data_api_trades", "data_api_activity")


def main(argv: list[str] | None = None) -> int:
    """Refuse to prune the corpus; ``argv`` is accepted and ignored."""
    del argv
    print(
        "prune_data_api: "
        f"{'/'.join(TABLES)} are a permanent research corpus "
        "(docs/RESEARCH.md, from January 2025); no rows were deleted. "
        "Remove this job from the schedule.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
