#!/usr/bin/env python
"""Record when high-frequency feed readings and METARs first appear.

Every ``--interval`` seconds, read each feed in ``polyweather.data.feeds`` and
the METARs of the same stations, and store readings not seen before with the
poll time as ``first_seen_at``. Readings found on the first poll after a
(re)start or after a polling gap get ``first_seen_at = NULL``: their arrival
time is unknown. ``scripts/feed_latency_report.py`` analyses the table.

Examples:
    .venv/bin/python scripts/probe_feeds.py --once
    .venv/bin/python scripts/probe_feeds.py --interval 30
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
from datetime import UTC, datetime, timedelta

import httpx
import psycopg

from polyweather.data.feeds import FEEDS, Feed, FeedObservation
from polyweather.data.metar import MetarClient
from polyweather.domain.settlement import parse_metar
from polyweather.storage import default_dsn

LOG = logging.getLogger("polyweather.feeds")
_INSERT = """
INSERT INTO feed_observations
    (source, station_icao, observed_at, temp_c, first_seen_at, report_type)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (source, station_icao, observed_at) DO NOTHING
"""
_HEALTH = """
INSERT INTO data_health (source, last_ts, lag_s, status, updated_at)
VALUES (%s, %s, %s, 'ok', now())
ON CONFLICT (source) DO UPDATE SET
    last_ts = EXCLUDED.last_ts,
    lag_s = EXCLUDED.lag_s,
    status = EXCLUDED.status,
    updated_at = now()
"""


async def _metar(metar: MetarClient, icaos: list[str]) -> list[tuple[FeedObservation, str]]:
    out = []
    for report in await metar.fetch_reports(icaos, hours=3):
        temp = parse_metar(report.raw).temp_c
        if temp is None:
            temp = report.temp_c
        if temp is None:
            continue
        observation = FeedObservation(
            "metar", report.station_icao, report.observed_at_utc, float(temp)
        )
        out.append((observation, report.report_type))
    return out


class Probe:
    def __init__(self, conn: psycopg.Connection, interval: float) -> None:
        self.conn = conn
        # A poll later than this after the previous good one cannot date arrivals.
        self.max_gap = timedelta(seconds=interval * 3)
        self.last_ok: dict[str, datetime] = {}

    def _store(self, key: str, now: datetime, rows: list[tuple[FeedObservation, str | None]]):
        last = self.last_ok.get(key)
        seen = now if last is not None and now - last <= self.max_gap else None
        with self.conn.cursor() as cursor:
            cursor.executemany(
                _INSERT,
                [
                    (o.source, o.station_icao, o.observed_at, o.temp_c, seen, kind)
                    for o, kind in rows
                ],
            )
            if key != "metar":
                source = key.split(":", 1)[0]
                last = max((o.observed_at for o, _ in rows), default=None)
                lag = int((now - last).total_seconds()) if last is not None else None
                cursor.execute(_HEALTH, (f"feed_{source}", last, lag))
        self.conn.commit()
        self.last_ok[key] = now

    async def poll(self, http: httpx.AsyncClient, metar: MetarClient) -> None:
        async def one(feed: Feed) -> None:
            try:
                rows = await feed.fetch(http, datetime.now(UTC))
            except (httpx.HTTPError, ValueError) as exc:
                LOG.warning("%s %s: %s: %s", feed.source, feed.icao, type(exc).__name__, exc)
                return
            self._store(f"{feed.source}:{feed.icao}", datetime.now(UTC), [(r, None) for r in rows])

        async def metars() -> None:
            try:
                rows = await _metar(metar, sorted({feed.icao for feed in FEEDS}))
            except (httpx.HTTPError, ValueError) as exc:
                LOG.warning("metar: %s: %s", type(exc).__name__, exc)
                return
            self._store("metar", datetime.now(UTC), list(rows))

        await asyncio.gather(*(one(feed) for feed in FEEDS), metars())


async def run(args: argparse.Namespace) -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    with psycopg.connect(args.dsn) as conn:
        probe = Probe(conn, args.interval)
        headers = {"User-Agent": "polyweather-feed-probe (+https://github.com/Rodvask/PolyWeather)"}
        async with (
            httpx.AsyncClient(timeout=20.0, headers=headers) as http,
            MetarClient(retries=0) as metar,
        ):
            while True:
                await probe.poll(http, metar)
                if args.once:
                    return 0
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=args.interval)
                if stop.is_set():
                    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=default_dsn())
    parser.add_argument("--interval", type=float, default=30.0)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # One request line per feed every poll would drown the container log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
