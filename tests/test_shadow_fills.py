from __future__ import annotations

from scripts.shadow_fills import _select_event_winners


def test_select_event_winners_keeps_best_buy_per_event() -> None:
    decisions: list[dict[str, object]] = [
        {"event_key": "event-a", "net_edge": 0.08, "decision": "BUY"},
        {"event_key": "event-a", "net_edge": 0.12, "decision": "BUY"},
        {"event_key": "event-a", "net_edge": 0.30, "decision": "NO_EDGE"},
        {"event_key": "event-b", "net_edge": 0.06, "decision": "BUY"},
    ]

    assert _select_event_winners(decisions) == 2
    assert [record["decision"] for record in decisions] == [
        "DUPLICATE_EVENT",
        "BUY",
        "NO_EDGE",
        "BUY",
    ]


def test_select_event_winners_ignores_events_without_buy() -> None:
    decisions: list[dict[str, object]] = [
        {"event_key": "event-a", "net_edge": 0.01, "decision": "NO_EDGE"},
        {"event_key": "event-a", "net_edge": 0.02, "decision": "NO_EDGE"},
    ]

    assert _select_event_winners(decisions) == 0
    assert all(record["decision"] == "NO_EDGE" for record in decisions)
