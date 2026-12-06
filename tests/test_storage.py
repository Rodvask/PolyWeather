from __future__ import annotations

import os
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from polyweather.data.clob import BookLevel, OrderBook, PricePoint
from polyweather.data.gamma import parse_gamma_event
from polyweather.data.metar import MetarReport
from polyweather.domain.models import (
    Bracket,
    BracketKind,
    QuoteTickRecord,
    SettlementStatistic,
    TradeTickRecord,
    Unit,
)
from polyweather.domain.predictions import BracketPrediction, ModelVersion, PredictionRun
from polyweather.domain.shadow import ShadowDecision, ShadowSettlement
from polyweather.storage import catalog_metadata_hash, payload_hash
from polyweather.storage import postgres as postgres_module
from polyweather.storage.postgres import PostgresStore, apply_migrations, table_row_counts

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def test_payload_hash_is_canonical() -> None:
    assert payload_hash({"b": 2, "a": 1}) == payload_hash({"a": 1, "b": 2})
    assert payload_hash({"a": Decimal("1.5")}) == payload_hash({"a": "1.5"})


def test_catalog_hash_ignores_volatile_fields_and_market_order() -> None:
    payload = {
        "id": "event-1",
        "slug": "highest-temperature-in-test-on-november-10-2026",
        "title": "Test",
        "active": True,
        "closed": False,
        "negRisk": True,
        "version": "v1",
        "liquidity": 100,
        "volume": 200,
        "updatedAt": "2026-11-10T02:00:00Z",
        "markets": [
            {
                "id": "market-1",
                "question": "10C?",
                "groupItemTitle": "10°C",
                "slug": "market-1",
                "conditionId": "0xabc",
                "clobTokenIds": '["yes-token", "no-token"]',
                "outcomes": '["Yes", "No"]',
                "orderMinSize": 5,
                "orderPriceMinTickSize": 0.01,
                "negRisk": True,
                "acceptingOrders": True,
                "closed": False,
                "lastTradePrice": 0.5,
                "bestBid": 0.48,
                "bestAsk": 0.52,
                "outcomePrices": '["0.5", "0.5"]',
                "liquidity": 10,
                "updatedAt": "2026-11-10T02:00:00Z",
            },
            {
                "id": "market-2",
                "question": "11C?",
                "groupItemTitle": "11°C",
                "slug": "market-2",
                "conditionId": "0xdef",
                "clobTokenIds": '["yes-token-2", "no-token-2"]',
                "outcomes": '["Yes", "No"]',
                "orderMinSize": 5,
                "orderPriceMinTickSize": 0.01,
                "negRisk": True,
                "acceptingOrders": True,
                "closed": False,
            },
        ],
    }
    event = parse_gamma_event(payload)
    changed = deepcopy(payload)
    changed["liquidity"] = 999
    changed["volume"] = 888
    changed["updatedAt"] = "2026-11-10T02:05:00Z"
    changed["markets"][0]["lastTradePrice"] = 0.55
    changed["markets"][0]["bestBid"] = 0.45
    changed["markets"][0]["outcomePrices"] = '["0.6", "0.4"]'
    changed["markets"][0]["updatedAt"] = "2026-11-10T02:05:00Z"
    changed["markets"].reverse()
    assert catalog_metadata_hash(event) == catalog_metadata_hash(parse_gamma_event(changed))

    changed["markets"][0]["orderPriceMinTickSize"] = 0.001
    assert catalog_metadata_hash(event) != catalog_metadata_hash(parse_gamma_event(changed))


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_market_vintage_is_written_only_when_the_market_changed() -> None:
    """A new event vintage must not re-insert markets that did not change."""
    assert TEST_DSN is not None
    suffix = uuid4().hex[:8]
    event_id_value = f"event-dedupe-{suffix}"
    market_id_value = f"market-dedupe-{suffix}"
    yes_token = f"yes-dedupe-{suffix}"

    def payload(*, title: str, tick_size: float, last_trade: float) -> dict[str, object]:
        return {
            "id": event_id_value,
            "slug": f"highest-temperature-in-dedupe-{suffix}",
            "title": title,
            "active": True,
            "closed": False,
            "negRisk": True,
            "markets": [
                {
                    "id": market_id_value,
                    "question": "10C?",
                    "groupItemTitle": "10°C",
                    "slug": market_id_value,
                    "conditionId": f"0x{suffix}",
                    "clobTokenIds": f'["{yes_token}", "no-dedupe-{suffix}"]',
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.5", "0.5"]',
                    "version": "v1",
                    "orderMinSize": 5,
                    "orderPriceMinTickSize": tick_size,
                    "negRisk": True,
                    "acceptingOrders": True,
                    "closed": False,
                    "lastTradePrice": last_trade,
                },
            ],
        }

    start = datetime(2026, 11, 10, 2, tzinfo=UTC)
    with PostgresStore(TEST_DSN) as store:
        try:
            first = parse_gamma_event(payload(title="Test", tick_size=0.01, last_trade=0.5))
            first_event = store.record_event(first, start)
            first_market = store.record_market(first_event, first.markets[0])

            # A new event vintage with an unchanged market (a volatile market
            # field and the event title changed) reuses the market row.
            second = parse_gamma_event(payload(title="Test v2", tick_size=0.01, last_trade=0.6))
            second_event = store.record_event(second, start + timedelta(hours=1))
            assert second_event != first_event
            assert store.record_market(second_event, second.markets[0]) == first_market

            # A changed stable projection writes one new row for the new vintage.
            third = parse_gamma_event(payload(title="Test v3", tick_size=0.001, last_trade=0.6))
            third_event = store.record_event(third, start + timedelta(hours=2))
            third_market = store.record_market(third_event, third.markets[0])
            assert third_market != first_market

            rows = store.conn.execute(
                """
                SELECT snapshot_id, event_snapshot_id, tick_size
                FROM market_snapshots
                WHERE market_id = %s
                ORDER BY snapshot_id
                """,
                (market_id_value,),
            ).fetchall()
            assert [(row[1], Decimal(row[2])) for row in rows] == [
                (first_event, Decimal("0.01")),
                (third_event, Decimal("0.001")),
            ]

            # The point-in-time readers still resolve the state of the moment.
            book = OrderBook(
                token_id=yes_token,
                market=market_id_value,
                bids=(BookLevel(price=Decimal("0.48"), size=Decimal("10")),),
                asks=(BookLevel(price=Decimal("0.52"), size=Decimal("12")),),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("5"),
                neg_risk=True,
                timestamp="1",
            )
            assert store.record_book(market_id_value, start + timedelta(minutes=30), book)
            before = store.latest_book(yes_token, as_of=start + timedelta(minutes=30))
            assert before is not None
            assert before[1].tick_size == Decimal("0.01")
            assert store.record_book(market_id_value, start + timedelta(hours=2), book)
            after = store.latest_book(yes_token, as_of=start + timedelta(hours=2))
            assert after is not None
            assert after[1].tick_size == Decimal("0.001")

            # Event-level readers still see the newest vintage.
            events = store.latest_events()
            assert [event.raw["title"] for event in events if event.event_id == event_id_value] == [
                "Test v3"
            ]
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_event_market_and_book_are_point_in_time() -> None:
    event = parse_gamma_event(
        {
            "id": "event-1",
            "slug": "highest-temperature-in-test-on-november-10-2026",
            "title": "Test",
            "active": True,
            "closed": False,
            "negRisk": True,
            "markets": [
                {
                    "id": "market-1",
                    "question": "10C?",
                    "groupItemTitle": "10°C",
                    "slug": "market-1",
                    "conditionId": "0xabc",
                    "clobTokenIds": '["yes-token", "no-token"]',
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.5", "0.5"]',
                    "version": "v1",
                    "orderMinSize": 5,
                    "orderPriceMinTickSize": 0.01,
                    "negRisk": True,
                    "acceptingOrders": True,
                    "closed": False,
                }
            ],
        }
    )
    market = event.markets[0]
    assert TEST_DSN is not None

    with PostgresStore(TEST_DSN) as store:
        try:
            observed_at = datetime(2026, 11, 10, tzinfo=UTC)
            event_id = store.record_event(event, observed_at)
            assert store.record_event(event, observed_at) == event_id
            market_id = store.record_market(event_id, market)
            book = OrderBook(
                token_id="yes-token",
                market="0xabc",
                bids=(BookLevel(price=Decimal("0.48"), size=Decimal("10")),),
                asks=(BookLevel(price=Decimal("0.52"), size=Decimal("12")),),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("5"),
                neg_risk=True,
                timestamp="1",
            )
            assert store.record_book("market-1", observed_at, book) is True
            assert store.record_book("market-1", observed_at, book) is False
            assert store.latest_book_quote("yes-token", as_of=observed_at) == (
                Decimal("0.48"),
                Decimal("0.52"),
                observed_at,
            )
            assert (
                store.latest_book_quote(
                    "yes-token",
                    as_of=observed_at - timedelta(seconds=1),
                )
                is None
            )
            stored_book = store.latest_book("yes-token", as_of=observed_at)
            assert stored_book is not None
            stored_at, full_book = stored_book
            assert stored_at == observed_at
            assert full_book.bids == book.bids
            assert full_book.asks == book.asks
            assert full_book.best_ask == book.best_ask
            assert full_book.tick_size == book.tick_size
            assert full_book.min_order_size == book.min_order_size
            assert full_book.neg_risk is True
            assert store.latest_book("yes-token", as_of=observed_at - timedelta(seconds=1)) is None
            assert (
                store.conn.execute(
                    "SELECT count(*) FROM event_snapshots WHERE event_id = 'event-1'"
                ).fetchone()[0]
                == 1
            )
            assert (
                store.conn.execute(
                    "SELECT count(*) FROM market_snapshots WHERE event_snapshot_id = %s",
                    (event_id,),
                ).fetchone()[0]
                == 1
            )
            assert (
                store.conn.execute(
                    "SELECT count(*) FROM book_snapshots WHERE market_id = 'market-1'"
                ).fetchone()[0]
                == 1
            )
            assert market_id > 0
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_quote_and_trade_ticks_are_append_only() -> None:
    assert TEST_DSN is not None
    token_id = f"test-token-{uuid4()}"
    instrument_id = f"0xtest-{token_id}.POLYMARKET"
    observed_at = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    quote = QuoteTickRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id="market-1",
        bid_price=Decimal("0.48"),
        ask_price=Decimal("0.52"),
        bid_size=Decimal("10"),
        ask_size=Decimal("12"),
        observed_at=observed_at,
        received_at=observed_at + timedelta(milliseconds=250),
    )
    trade = TradeTickRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id="market-1",
        price=Decimal("0.50"),
        size=Decimal("5"),
        aggressor_side="BUY",
        exchange_trade_id="trade-1",
        observed_at=observed_at,
        received_at=observed_at + timedelta(milliseconds=250),
    )
    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_quote_ticks([quote]) == 1
            assert store.record_quote_ticks([quote]) == 0
            assert store.record_trade_ticks([trade]) == 1
            assert store.record_trade_ticks([trade]) == 0
            quote_row = store.conn.execute(
                """
                SELECT token_id, observed_at, bid_price, ask_price, bid_size, ask_size
                FROM quote_ticks WHERE token_id = %s
                """,
                (token_id,),
            ).fetchone()
            assert quote_row == (
                token_id,
                observed_at,
                Decimal("0.480000"),
                Decimal("0.520000"),
                Decimal("10.000000"),
                Decimal("12.000000"),
            )
            trade_row = store.conn.execute(
                """
                SELECT token_id, observed_at, price, size, aggressor_side
                FROM trade_ticks WHERE token_id = %s
                """,
                (token_id,),
            ).fetchone()
            assert trade_row == (
                token_id,
                observed_at,
                Decimal("0.500000"),
                Decimal("5.000000"),
                "BUY",
            )
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_metar_revision_is_append_only() -> None:
    assert TEST_DSN is not None
    observed_at = datetime(2026, 11, 10, 1, 53, tzinfo=UTC)
    report = MetarReport(
        station_icao="KZZZ",
        observed_at_utc=observed_at,
        report_type="METAR",
        raw="METAR KZZZ 100153Z 27008KT 10SM CLR 23/17 A3000 RMK AO2 T02280172",
        temp_c=Decimal("22.8"),
        dewpoint_c=Decimal("17.2"),
        is_correction=False,
    )
    correction = MetarReport(
        station_icao="KZZZ",
        observed_at_utc=observed_at,
        report_type="METAR",
        raw="METAR COR KZZZ 100153Z 27008KT 10SM CLR 22/17 A3000 RMK AO2 T02220172",
        temp_c=Decimal("22.2"),
        dewpoint_c=Decimal("17.2"),
        is_correction=True,
    )

    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_metar(report) is True
            assert store.record_metar(report) is False
            assert store.record_metar(correction) is True
            rows = store.conn.execute(
                """
                SELECT report_type, is_correction, temp_c
                FROM metar_reports
                WHERE station_icao = 'KZZZ' AND observed_at_utc = %s
                ORDER BY is_correction
                """,
                (observed_at,),
            ).fetchall()
            assert rows == [("METAR", False, Decimal("22.8")), ("METAR", True, Decimal("22.2"))]
            store.record_health("metar-integration-test", last_ts=observed_at, status="ok", lag_s=0)
            assert store.conn.execute(
                "SELECT status FROM data_health WHERE source = 'metar-integration-test'"
            ).fetchone() == ("ok",)
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_price_history_is_deduplicated() -> None:
    assert TEST_DSN is not None
    points = (
        PricePoint(timestamp=1794275580, price=Decimal("0.42")),
        PricePoint(timestamp=1794275640, price=Decimal("0.43")),
    )
    with PostgresStore(TEST_DSN) as store:
        try:
            assert (
                store.record_prices("price-test-token", "price-test-market", points, fidelity_min=1)
                == 2
            )
            assert (
                store.record_prices("price-test-token", "price-test-market", points, fidelity_min=1)
                == 0
            )
            rows = store.conn.execute(
                """
                SELECT observed_at, price
                FROM price_history
                WHERE token_id = 'price-test-token'
                ORDER BY observed_at
                """
            ).fetchall()
            assert rows == [
                (datetime(2026, 11, 10, 1, 53, tzinfo=UTC), Decimal("0.42")),
                (datetime(2026, 11, 10, 1, 54, tzinfo=UTC), Decimal("0.43")),
            ]
            assert store.latest_price("price-test-token") == (
                datetime(2026, 11, 10, 1, 54, tzinfo=UTC),
                Decimal("0.43"),
            )
            assert store.latest_price(
                "price-test-token",
                as_of=datetime(2026, 11, 10, 1, 53, 30, tzinfo=UTC),
            ) == (datetime(2026, 11, 10, 1, 53, tzinfo=UTC), Decimal("0.42"))
            assert (
                store.latest_price(
                    "price-test-token",
                    as_of=datetime(2026, 11, 10, 1, 52, tzinfo=UTC),
                )
                is None
            )
            store.conn.execute(
                """
                INSERT INTO settlement_labels (
                    station_id, date_local, statistic, source, input_source, value,
                    unit, bracket, report_count, routine_report_count, parser_version
                ) VALUES ('KZZZ', '2030-01-02', 'highest', 'metar_routine',
                          'iem_asos', 88, 'F', '', 1, 1, 'test')
                """
            )
            assert store.latest_label(
                station_id="KZZZ",
                date_local=date(2030, 1, 2),
                statistic=SettlementStatistic.HIGHEST,
            ) == (Decimal("88"), Unit.F, "")
            store.conn.execute(
                """
                INSERT INTO previous_daily_forecasts (
                    station_id, model, lead_days, date_local, statistic, value,
                    unit, hour_count, source, fetched_at
                ) VALUES ('KZZZ', 'gfs_seamless', 1, '2030-01-02', 'highest',
                          20, '°C', 24, 'test', now())
                """
            )
            assert store.deterministic_forecast_value(
                station_id="KZZZ",
                date_local=date(2030, 1, 2),
                statistic=SettlementStatistic.HIGHEST,
                model="gfs_seamless",
                lead_days=1,
            ) == (Decimal("20"), Unit.C)
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_prediction_run_is_idempotent() -> None:
    assert TEST_DSN is not None
    config = {"model": "gfs_seamless", "version": "test"}
    run = PredictionRun(
        as_of=datetime(2030, 1, 1, 12, tzinfo=UTC),
        data_cutoff=date(2030, 1, 1),
        target_date=date(2030, 1, 2),
        model="gfs_seamless",
        model_version="test-v0",
        lead_days=1,
        min_samples=60,
        confidence=0.95,
        config_hash=payload_hash(config),
        config=config,
    )
    prediction = BracketPrediction(
        station_id="KLAX",
        statistic=SettlementStatistic.HIGHEST,
        event_id="event-test",
        event_slug="highest-temperature-in-test-on-january-2-2030",
        market_id="market-test",
        condition_id="0xcondition",
        yes_token="yes-token",
        bracket=Bracket(
            label="80°F",
            kind=BracketKind.CLOSED,
            low=Decimal("79.5"),
            high=Decimal("80.5"),
            unit=Unit.F,
            width=Decimal("1"),
        ),
        forecast_f=Decimal("80"),
        probability=0.5,
        probability_lcb=0.4,
        market_price=0.45,
        market_price_source="book",
        market_price_observed_at=datetime(2030, 1, 1, 11, 59, tzinfo=UTC),
        edge=0.05,
        edge_lcb=-0.05,
        features_hash=payload_hash({"station_id": "KLAX", "forecast_f": "80"}),
    )
    gamma_prediction = replace(
        prediction,
        market_id="market-test-gamma",
        yes_token="yes-token-gamma",
        market_price=0.4,
        market_price_source="gamma",
        market_price_observed_at=None,
        edge=0.1,
        edge_lcb=0.0,
        features_hash=payload_hash({"station_id": "KLAX", "forecast_f": "80", "source": "gamma"}),
    )

    with PostgresStore(TEST_DSN) as store:
        try:
            run_id = store.record_prediction_run(run, [prediction, gamma_prediction])
            assert run_id > 0
            assert store.record_prediction_run(run, [prediction, gamma_prediction]) == run_id
            assert (
                store.conn.execute(
                    "SELECT count(*) FROM bracket_predictions WHERE run_id = %s",
                    (run_id,),
                ).fetchone()[0]
                == 2
            )
            row = store.conn.execute(
                """
                SELECT probability, probability_lcb, market_price,
                       market_price_source, market_price_observed_at
                FROM bracket_predictions
                WHERE run_id = %s AND station_id = 'KLAX' AND market_id = 'market-test'
                """,
                (run_id,),
            ).fetchone()
            assert row == (
                Decimal("0.5"),
                Decimal("0.4"),
                Decimal("0.45"),
                "book",
                datetime(2030, 1, 1, 11, 59, tzinfo=UTC),
            )
            gamma_row = store.conn.execute(
                """
                SELECT market_price, market_price_source, market_price_observed_at
                FROM bracket_predictions
                WHERE run_id = %s AND market_id = 'market-test-gamma'
                """,
                (run_id,),
            ).fetchone()
            assert gamma_row == (Decimal("0.4"), "gamma", None)
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_shadow_decisions_are_idempotent_and_settle() -> None:
    assert TEST_DSN is not None
    config = {"logic_version": 1, "selection": "best_net_edge_per_event"}
    run = PredictionRun(
        as_of=datetime(2031, 1, 1, 12, tzinfo=UTC),
        data_cutoff=date(2031, 1, 1),
        target_date=date(2031, 1, 2),
        model="ensemble",
        model_version="shadow-test-v0",
        lead_days=1,
        min_samples=60,
        confidence=0.95,
        config_hash=payload_hash(config),
        config=config,
    )
    prediction = BracketPrediction(
        station_id="KLAX",
        statistic=SettlementStatistic.HIGHEST,
        event_id="event-shadow-test",
        event_slug="highest-temperature-in-test-on-january-2-2031",
        market_id="market-shadow-test",
        condition_id=None,
        yes_token="yes-shadow-test",
        bracket=Bracket(
            label="80°F",
            kind=BracketKind.CLOSED,
            low=Decimal("79.5"),
            high=Decimal("80.5"),
            unit=Unit.F,
            width=Decimal("1"),
        ),
        forecast_f=Decimal("80"),
        probability=0.5,
        probability_lcb=0.4,
        market_price=None,
        market_price_source=None,
        market_price_observed_at=None,
        edge=None,
        edge_lcb=None,
        features_hash=payload_hash({"station_id": "KLAX", "forecast_f": "80"}),
    )
    now = datetime(2031, 1, 3, 12, tzinfo=UTC)

    with PostgresStore(TEST_DSN) as store:
        try:
            run_id = store.record_prediction_run(run, [prediction])
            prediction_id = store.conn.execute(
                """
                SELECT prediction_id FROM bracket_predictions
                WHERE run_id = %s AND market_id = 'market-shadow-test'
                """,
                (run_id,),
            ).fetchone()[0]
            decision = ShadowDecision(
                run_id=run_id,
                prediction_id=int(prediction_id),
                config_hash=payload_hash(config),
                config=config,
                event_id="event-shadow-test",
                station_id="KLAX",
                statistic="highest",
                market_id="market-shadow-test",
                yes_token="yes-shadow-test",
                bracket_label="80°F",
                probability=0.5,
                probability_lcb=0.4,
                book_observed_at=datetime(2031, 1, 1, 11, 59, tzinfo=UTC),
                best_ask=0.45,
                fill_shares=50.0,
                fill_average_price=0.06,
                fill_notional=3.0,
                fill_fee=0.141,
                fee_per_share=0.00282,
                net_edge=0.05,
                decision="BUY",
                drift_multiplier=0.5,
                drift_reason="drift_warning",
            )
            assert store.record_shadow_decisions([decision]) == 1
            assert store.record_shadow_decisions([decision]) == 0
            decision_id = store.conn.execute(
                "SELECT decision_id FROM shadow_decisions WHERE run_id = %s",
                (run_id,),
            ).fetchone()[0]
            assert store.conn.execute(
                "SELECT drift_multiplier, drift_reason "
                "FROM shadow_decisions WHERE decision_id = %s",
                (decision_id,),
            ).fetchone() == (0.5, "drift_warning")
            book = OrderBook(
                token_id="yes-shadow-test",
                market="0xshadow",
                bids=(BookLevel(price=Decimal("0.40"), size=Decimal("10")),),
                asks=(BookLevel(price=Decimal("0.42"), size=Decimal("10")),),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
                neg_risk=False,
                timestamp="1",
            )
            book_at = datetime(2031, 1, 2, 11, tzinfo=UTC)
            assert store.record_book("market-shadow-test", book_at, book) is True
            before, _ = store.shadow_portfolio(
                as_of=datetime(2031, 1, 2, 10, tzinfo=UTC),
                run_id=run_id,
            )
            assert len(before) == 1
            assert before[0].mark_bid is None
            as_of = datetime(2031, 1, 2, 12, tzinfo=UTC)
            positions, pnls = store.shadow_portfolio(as_of=as_of, run_id=run_id)
            assert len(positions) == 1
            assert positions[0].event_id == "event-shadow-test"
            assert positions[0].notional == pytest.approx(3.0)
            assert positions[0].decision_id == int(decision_id)
            assert positions[0].token_id == "yes-shadow-test"
            assert positions[0].shares == pytest.approx(50.0)
            assert positions[0].fee == pytest.approx(0.141)
            assert positions[0].mark_bid == pytest.approx(0.40)
            assert positions[0].mark_observed_at == book_at
            assert positions[0].unrealized_pnl == pytest.approx(50.0 * 0.40 - 3.0 - 0.141)
            assert pnls == []
            excluded, _ = store.shadow_portfolio(
                as_of=as_of,
                run_id=run_id,
                exclude_run_id=run_id,
            )
            assert excluded == []
            settlement = ShadowSettlement(
                decision_id=int(decision_id),
                label_id=123,
                outcome=True,
                pnl=46.859,
                settled_at=now,
            )
            assert store.settle_shadow_decisions([settlement]) == 1
            assert store.settle_shadow_decisions([settlement]) == 0
            assert store.conn.execute(
                "SELECT outcome, pnl, settlement_label_id, settled_at "
                "FROM shadow_decisions WHERE decision_id = %s",
                (decision_id,),
            ).fetchone() == (True, Decimal("46.859"), 123, now)
            revised = ShadowSettlement(
                decision_id=int(decision_id),
                label_id=456,
                outcome=False,
                pnl=-3.141,
                settled_at=now,
            )
            assert store.settle_shadow_decisions([revised]) == 1
            assert store.settle_shadow_decisions([revised]) == 0
            assert store.conn.execute(
                "SELECT outcome, pnl, settlement_label_id, settled_at "
                "FROM shadow_decisions WHERE decision_id = %s",
                (decision_id,),
            ).fetchone() == (False, Decimal("-3.141"), 456, now)
            repaired_at = now + timedelta(hours=1)
            repaired = ShadowSettlement(
                decision_id=int(decision_id),
                label_id=456,
                outcome=False,
                pnl=-3.141,
                settled_at=repaired_at,
            )
            assert store.settle_shadow_decisions([repaired]) == 1
            assert store.settle_shadow_decisions([repaired]) == 0
            assert store.conn.execute(
                "SELECT settled_at FROM shadow_decisions WHERE decision_id = %s",
                (decision_id,),
            ).fetchone() == (repaired_at,)
            positions, pnls = store.shadow_portfolio(
                as_of=datetime(2031, 1, 2, 12, tzinfo=UTC),
                run_id=run_id,
            )
            assert len(positions) == 1
            assert pnls == []
            positions, pnls = store.shadow_portfolio(
                as_of=datetime(2031, 1, 4, 12, tzinfo=UTC),
                run_id=run_id,
            )
            assert positions == []
            assert len(pnls) == 1
            assert pnls[0].pnl == pytest.approx(-3.141)

            duplicate_config = {**config, "variant": "duplicate"}
            duplicate_run = replace(
                run,
                model_version="shadow-test-duplicate",
                config_hash=payload_hash(duplicate_config),
                config=duplicate_config,
            )
            duplicate_prediction = replace(
                prediction,
                market_id="market-shadow-duplicate",
                yes_token="yes-shadow-duplicate",
            )
            duplicate_run_id = store.record_prediction_run(
                duplicate_run,
                [duplicate_prediction],
            )
            duplicate_prediction_id = store.conn.execute(
                """
                SELECT prediction_id FROM bracket_predictions
                WHERE run_id = %s AND market_id = 'market-shadow-duplicate'
                """,
                (duplicate_run_id,),
            ).fetchone()[0]
            duplicate_decision = replace(
                decision,
                run_id=duplicate_run_id,
                prediction_id=int(duplicate_prediction_id),
                config_hash=payload_hash(duplicate_config),
                config=duplicate_config,
                market_id="market-shadow-duplicate",
                yes_token="yes-shadow-duplicate",
            )
            assert store.record_shadow_decisions([duplicate_decision]) == 1
            positions, pnls = store.shadow_portfolio(
                as_of=datetime(2031, 1, 4, 12, tzinfo=UTC),
            )
            assert positions == []
            assert len(pnls) == 1
            assert pnls[0].pnl == pytest.approx(-3.141)
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_model_registry_is_immutable() -> None:
    config = {"model": "test", "n_samples": 1}
    version = ModelVersion(
        model_version=f"test-registry-{uuid4().hex}",
        model_family="empirical_residual_baseline",
        data_cutoff=date(2026, 11, 9),
        config_hash=payload_hash(config),
        config=config,
        artifact_path="/tmp/model.json",
        artifact_sha256="a" * 64,
    )

    with PostgresStore(TEST_DSN) as store:
        try:
            store.record_model_version(version)
            assert store.model_version_sha256(version.model_version) == "a" * 64
            store.record_model_version(version)
            with pytest.raises(ValueError, match="already exists"):
                store.record_model_version(replace(version, artifact_sha256="b" * 64))
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_model_evaluation_append_is_idempotent_per_snapshot() -> None:
    assert TEST_DSN is not None
    version = ModelVersion(
        model_version=f"test-evaluation-{uuid4().hex}",
        model_family="empirical_residual_baseline",
        data_cutoff=date(2026, 11, 9),
        config_hash=payload_hash({"model": "test", "lead_days": 1}),
        config={"model": "test", "lead_days": 1},
        artifact_path="/tmp/model.json",
        artifact_sha256="a" * 64,
    )
    evaluated_at = datetime.now(UTC)

    with PostgresStore(TEST_DSN) as store:
        try:
            store.record_model_version(version)
            for _ in range(2):
                store.record_model_evaluation(
                    model_version=version.model_version,
                    window_start=date(2026, 11, 10),
                    window_end=date(2026, 11, 10),
                    n_ladders=3,
                    n_brackets=12,
                    brier=0.12,
                    logloss=0.4,
                    top1=0.7,
                    is_best=True,
                    promote=True,
                    current_champion=None,
                    reason="no_champion",
                    n_decisions=3,
                    n_orders=2,
                    n_filled=2,
                    n_settled=2,
                    notional=10.0,
                    fees=0.5,
                    net_pnl=2.0,
                    wins=2,
                    roi=2.0 / 10.5,
                    fill_rate=1.0,
                    avg_slippage=0.1,
                    evaluated_at=evaluated_at,
                )
            rows = store.conn.execute(
                "SELECT n_ladders, n_brackets, brier, top1, is_best, promote, reason "
                "FROM model_evaluations WHERE model_version = %s",
                (version.model_version,),
            ).fetchall()
            assert rows == [(3, 12, 0.12, 0.7, True, True, "no_champion")]
            economic = store.conn.execute(
                "SELECT n_settled, net_pnl, roi, fill_rate, avg_slippage "
                "FROM model_evaluations WHERE model_version = %s",
                (version.model_version,),
            ).fetchone()
            assert economic == (2, 2.0, pytest.approx(2.0 / 10.5), 1.0, 0.1)
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_apply_migrations_commits_before_connection_close(tmp_path, monkeypatch) -> None:
    (tmp_path / "0001_probe.sql").write_text(
        "CREATE TABLE migration_probe (id INTEGER);",
        encoding="utf-8",
    )
    monkeypatch.setattr("polyweather.storage.postgres.MIGRATIONS_DIR", tmp_path)
    schema = f"migration_test_{uuid4().hex[:12]}"

    conn = psycopg.connect(TEST_DSN, autocommit=False)
    try:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        conn.commit()
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        conn.commit()
        apply_migrations(conn)
        # The caller closes without an explicit commit; apply_migrations must
        # have persisted both the DDL and its schema_migrations row.
    finally:
        conn.close()

    check = psycopg.connect(TEST_DSN, autocommit=False)
    try:
        check.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        check.commit()
        versions = check.execute("SELECT version FROM schema_migrations").fetchall()
        assert versions == [("0001_probe.sql",)]
        assert check.execute("SELECT to_regclass('migration_probe')").fetchone() == (
            "migration_probe",
        )
    finally:
        check.rollback()
        check.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        check.commit()
        check.close()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_quote_window_keeps_latest_row_per_timestamp() -> None:
    assert TEST_DSN is not None
    token_id = f"quote-window-{uuid4()}"
    instrument_id = f"{token_id}.POLYMARKET"
    start = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)

    def tick(offset_s: int, bid: str, ask: str) -> QuoteTickRecord:
        observed_at = start + timedelta(seconds=offset_s)
        return QuoteTickRecord(
            token_id=token_id,
            instrument_id=instrument_id,
            market_id="market-1",
            bid_price=Decimal(bid),
            ask_price=Decimal(ask),
            bid_size=Decimal("10"),
            ask_size=Decimal("12"),
            observed_at=observed_at,
            received_at=observed_at,
        )

    with PostgresStore(TEST_DSN) as store:
        try:
            assert (
                store.record_quote_ticks(
                    [
                        tick(0, "0.48", "0.52"),
                        tick(0, "0.49", "0.53"),
                        tick(1, "0.50", "0.54"),
                        tick(2, "0.49", "0.49"),
                        tick(3, "0.51", "0.55"),
                    ],
                )
                == 5
            )
            rows = store.quote_window(
                token_id,
                start=start,
                end=start + timedelta(seconds=2),
            )
            assert rows == [
                (
                    start,
                    Decimal("0.490000"),
                    Decimal("0.530000"),
                    Decimal("10.000000"),
                    Decimal("12.000000"),
                ),
                (
                    start + timedelta(seconds=1),
                    Decimal("0.500000"),
                    Decimal("0.540000"),
                    Decimal("10.000000"),
                    Decimal("12.000000"),
                ),
            ]
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_table_row_counts_uses_estimates_only_for_large_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert TEST_DSN is not None
    big = f"rowcount_big_{uuid4().hex[:8]}"
    small = f"rowcount_small_{uuid4().hex[:8]}"
    with psycopg.connect(TEST_DSN) as conn:
        try:
            for name, rows in ((big, 50), (small, 3)):
                conn.execute(sql.SQL("CREATE TABLE {} (n int)").format(sql.Identifier(name)))
                conn.execute(
                    sql.SQL("INSERT INTO {} SELECT generate_series(1, %s)").format(
                        sql.Identifier(name),
                    ),
                    (rows,),
                )
            conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(big)))
            # Rows added after ANALYZE are invisible to the estimate.
            conn.execute(sql.SQL("INSERT INTO {} VALUES (0)").format(sql.Identifier(big)))
            monkeypatch.setattr(postgres_module, "EXACT_COUNT_BELOW", 10)
            counts = table_row_counts(conn, [big, small])
            # The analyzed table reports its estimate; the never-analyzed one is exact.
            assert counts == {big: 50, small: 3}
        finally:
            conn.rollback()
