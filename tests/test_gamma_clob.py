from __future__ import annotations

from decimal import Decimal

from polyweather.data.clob import parse_order_book
from polyweather.data.gamma import is_weather_event, parse_gamma_event, parse_gamma_market


def _market(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": "123",
        "question": "Will the high temperature in London be 13°C or above on November 9?",
        "groupItemTitle": "13°C or above",
        "slug": "will-the-high-temperature-in-london-be-13c-or-above-on-november-9",
        "conditionId": "0xabc",
        "clobTokenIds": '["yes-token", "no-token"]',
        "outcomes": '["Yes", "No"]',
        "outcomePrices": '["0.4", "0.6"]',
        "version": "v1",
        "marketProtocol": None,
        "fees": '{"rate": 0.05, "exponent": 1, "takerOnly": true, "rebateRate": 0.25}',
        "orderMinSize": "5",
        "orderPriceMinTickSize": "0.001",
        "negRisk": True,
        "acceptingOrders": True,
        "closed": False,
        "endDate": "2026-11-09T12:00:00Z",
        "description": "Resolves from routine METAR.",
    }
    payload.update(overrides)
    return payload


def test_parse_gamma_market_json_fields() -> None:
    market = parse_gamma_market(_market())
    assert market.clob_token_ids == ("yes-token", "no-token")
    assert market.outcomes == ("Yes", "No")
    assert market.outcome_prices == (Decimal("0.4"), Decimal("0.6"))
    assert market.version == "v1"
    assert market.market_protocol is None
    assert market.fees["rate"] == 0.05
    assert market.min_order_size == Decimal("5")
    assert market.tick_size == Decimal("0.001")
    assert market.neg_risk is True


def test_parse_gamma_market_v2_uses_position_ids_and_fee_schedule() -> None:
    market = parse_gamma_market(
        _market(
            version="v2",
            marketProtocol="polygon",
            positionIds='["position-yes", "position-no"]',
            clobTokenIds='["clob-yes", "clob-no"]',
            feeSchedule=(
                '{"rate": 0.05, "exponent": 1, "takerOnly": true, "rebateRate": 0.15}'
            ),
            resolutionStatus="resolved",
        )
    )
    assert market.token_ids == ("position-yes", "position-no")
    assert market.yes_token == "position-yes"
    assert market.no_token == "position-no"
    assert market.fee_schedule["rate"] == 0.05
    assert market.resolution_status == "resolved"


def test_parse_gamma_market_unknown_version_has_no_tokens() -> None:
    market = parse_gamma_market(_market(version="v3"))
    assert market.token_ids == ()
    assert market.yes_token is None
    assert market.no_token is None


def test_parse_gamma_event_filters_weather() -> None:
    event = parse_gamma_event(
        {
            "id": "event-1",
            "slug": "highest-temperature-in-london-on-november-9-2026",
            "title": "Highest temperature in London on November 9?",
            "active": True,
            "closed": False,
            "negRisk": True,
            "markets": [_market()],
        }
    )
    assert is_weather_event(event)
    assert len(event.markets) == 1
    assert event.markets[0].event_id == "event-1"


def test_parse_order_book_levels() -> None:
    book = parse_order_book(
        "yes-token",
        {
            "market": "0xabc",
            "bids": [
                {"price": "0.40", "size": "100"},
                {"price": "0.41", "size": "50"},
            ],
            "asks": [
                {"price": "0.45", "size": "80"},
                {"price": "0.44", "size": "20"},
            ],
            "tick_size": "0.001",
            "min_order_size": "5",
            "neg_risk": True,
            "timestamp": "123",
        },
    )
    assert book.best_bid is not None
    assert book.best_bid.price == Decimal("0.41")
    assert book.best_ask is not None
    assert book.best_ask.price == Decimal("0.44")
    assert book.mid == Decimal("0.425")
    assert book.spread == Decimal("0.03")
