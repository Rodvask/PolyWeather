from __future__ import annotations

from decimal import Decimal

import pytest

from polyweather.domain.models import WssBookLevel
from polyweather.ops.wss_book import MissingSnapshotError, ReplayedBook, replay


def _level(
    action: str,
    side: str | None,
    price: str,
    size: str,
    *,
    order_id: int | None = 0,
) -> WssBookLevel:
    return WssBookLevel(
        action=action,
        side=side,
        price=price,
        size=size,
        order_id=order_id,
    )


def test_replayed_book_applies_levels_and_snapshot_reset() -> None:
    book = ReplayedBook()
    book.apply_snapshot(
        (
            _level("CLEAR", None, "0", "0"),
            _level("ADD", "BUY", "0.40", "10"),
            _level("ADD", "SELL", "0.45", "20"),
        )
    )
    book.apply_level(_level("UPDATE", "SELL", "0.45", "7"))
    book.apply_level(_level("DELETE", "BUY", "0.40", "0"))

    assert book.best_bid is None
    assert book.best_ask == Decimal("0.45")
    assert book.mid is None
    assert book.spread is None
    assert book.depth_at(Decimal("0.45")) == (Decimal("7"), 1)


def test_replay_requires_native_snapshot() -> None:
    with pytest.raises(MissingSnapshotError, match="native WSS snapshot"):
        replay([(False, (_level("ADD", "SELL", "0.4", "1"),))])
    with pytest.raises(MissingSnapshotError, match="no rows"):
        replay([])


def test_replay_accepts_later_snapshot_as_reset() -> None:
    book = replay(
        [
            (True, (_level("ADD", "SELL", "0.40", "5"),)),
            (False, (_level("ADD", "SELL", "0.45", "6"),)),
            (True, (_level("ADD", "SELL", "0.50", "7"),)),
        ]
    )

    assert book.asks == {Decimal("0.50"): Decimal("7")}


def test_replay_of_snapshot_only_rows_uses_last_snapshot() -> None:
    # The collector now persists periodic full snapshots instead of deltas, so
    # every row is its own anchor and the last one wins.
    book = replay(
        [
            (True, (_level("ADD", "BUY", "0.40", "5"),)),
            (True, (_level("ADD", "BUY", "0.42", "8"),)),
            (True, ()),
        ]
    )

    assert book.bids == {}
    assert book.best_bid is None


def test_replayed_book_rejects_unknown_action_and_side() -> None:
    book = ReplayedBook()
    with pytest.raises(ValueError, match="unknown book action"):
        book.apply_level(_level("MOVE", "BUY", "0.4", "1"))
    with pytest.raises(ValueError, match="no usable side"):
        book.apply_level(_level("ADD", None, "0.4", "1"))
