#!/usr/bin/env python
"""Run the observation-driven trading engine (paper by default).

Every ``ENGINE_INTERVAL_S`` seconds: refresh the daily-high catalog, record new
METARs, price each ladder from the station's history, then enter, hold or exit
positions. ``ENGINE_MODE=live`` trades real money and refuses to start without
the explicit confirmation described in ``polyweather.engine.config``. Creating
the halt file (``make halt``) stops all new orders until it is removed.

Examples:
    .venv/bin/python scripts/engine.py --once
    ENGINE_MODE=paper .venv/bin/python scripts/engine.py
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import time

import httpx
import psycopg

from polyweather.data.ensemble import OpenMeteoEnsembleClient
from polyweather.data.gamma import GammaClient
from polyweather.data.metar import MetarClient
from polyweather.engine.config import ConfigError, load_config
from polyweather.engine.execution import Executor, LiveExecutor, PaperExecutor
from polyweather.engine.notify import Notifier
from polyweather.engine.runner import Engine
from polyweather.storage import default_dsn
from polyweather.storage.postgres import PostgresStore

LOG = logging.getLogger("polyweather.engine")


def _acquire_lock(dsn: str, mode: str) -> psycopg.Connection | None:
    conn = psycopg.connect(dsn, autocommit=True)
    row = conn.execute(
        "SELECT pg_try_advisory_lock(hashtext(%s))", (f"polyweather-engine-{mode}",)
    ).fetchone()
    if not row or not row[0]:
        conn.close()
        return None
    return conn


async def run(args: argparse.Namespace) -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        LOG.error("invalid engine configuration: %s", exc)
        return 2
    lock = _acquire_lock(args.dsn, config.mode)
    if lock is None:
        LOG.error("another %s engine holds the lock; exiting", config.mode)
        return 1
    executor: Executor
    if config.mode == "live":
        assert config.private_key is not None  # load_config enforces it
        executor = LiveExecutor(private_key=config.private_key, wallet=config.wallet)
    else:
        executor = PaperExecutor()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    LOG.info("engine starting: %s", config.public())
    try:
        with PostgresStore(args.dsn) as pg:
            async with (
                httpx.AsyncClient(timeout=20) as http,
                GammaClient(timeout=30) as gamma,
                MetarClient(timeout=30) as metar,
                OpenMeteoEnsembleClient(timeout=30) as forecast,
            ):
                notifier = Notifier(
                    webhook_url=config.notify_webhook_url,
                    telegram_token=config.telegram_bot_token,
                    telegram_chat_id=config.telegram_chat_id,
                )
                engine = Engine(
                    config, pg, executor, http=http, gamma=gamma, metar=metar,
                    forecast=forecast, notifier=notifier,
                )
                while not stop.is_set():
                    started = time.monotonic()
                    try:
                        report = await engine.run_cycle()
                        LOG.info(
                            "cycle: events=%d candidates=%d orders=%d errors=%s",
                            report.events, report.candidates, report.orders, report.errors,
                        )
                    except Exception:
                        # One bad cycle must not stop position management.
                        LOG.exception("engine cycle failed")
                        pg.conn.rollback()
                        engine.store.drop_unfinished_cycles(config.mode)
                        pg.commit()
                    if args.once:
                        break
                    remaining = config.interval_s - (time.monotonic() - started)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), max(1.0, remaining))
    finally:
        if isinstance(executor, LiveExecutor):
            executor.close()
        lock.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=default_dsn())
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request otherwise
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
