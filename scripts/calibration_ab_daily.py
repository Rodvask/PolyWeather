#!/usr/bin/env python
"""Run the calibration A/B for the latest completed local target date.

The daily shadow cycle writes both the uncalibrated ensemble run and the
calibration candidate run. This wrapper runs after the label backfills and
persists one JSON artifact under ``artifacts/calibration_ab/<date>.json``. It
does not promote calibration; a separate explicit promotion gate remains
required.

The target date is the latest local day that has closed in every shortlist
timezone, matching the forward scorer's boundary. Running at 09:25 UTC uses the
prior UTC date; the 13:25 retry overwrites the same artifact with any new labels
and pairs.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from polyweather.domain.stations import initial_stations

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS_DIR = Path(os.getenv("ARTIFACTS_DIR", str(ROOT / "artifacts")))


def latest_complete_target(now: datetime) -> date:
    """Latest target date whose local day has ended for every station."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return min(
        now.astimezone(ZoneInfo(station.timezone)).date() - timedelta(days=1)
        for station in initial_stations()
    )


def main() -> int:
    end = latest_complete_target(datetime.now(UTC))
    output = ARTIFACTS_DIR / "calibration_ab" / f"{end.isoformat()}.json"
    command = [
        sys.executable,
        str(ROOT / "scripts" / "calibration_ab.py"),
        "--end",
        end.isoformat(),
        "--json-out",
        str(output),
    ]
    result = subprocess.run(
        command,
        cwd=ROOT,
        env={**os.environ},
        check=False,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
