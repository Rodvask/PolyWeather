from __future__ import annotations

from datetime import date
from typing import Any

import httpx
import pytest

from polyweather.data.gamma import GammaClient


def _event(
    event_id: str,
    slug: str,
    *,
    active: bool = True,
    closed: bool = False,
) -> dict[str, Any]:
    return {
        "id": event_id,
        "slug": slug,
        "title": slug,
        "active": active,
        "closed": closed,
        "negRisk": True,
        "markets": [],
    }


def _client(handler: Any) -> GammaClient:
    http = httpx.AsyncClient(
        base_url="https://gamma-api.polymarket.com",
        transport=httpx.MockTransport(handler),
    )
    return GammaClient(http=http)


async def test_fetch_all_events_paginates_and_dedupes() -> None:
    pages = {
        0: [
            _event("1", "highest-temperature-in-nyc-on-november-10-2026"),
            _event("2", "lowest-temperature-in-nyc-on-november-10-2026"),
        ],
        2: [
            _event("2", "lowest-temperature-in-nyc-on-november-10-2026"),
            _event("3", "highest-temperature-in-london-on-november-10-2026"),
        ],
        4: [_event("4", "lowest-temperature-in-london-on-november-10-2026")],
    }
    offsets: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        offsets.append(offset)
        return httpx.Response(200, json=pages.get(offset, []))

    client = _client(handler)
    events = await client.fetch_all_events(page_size=2, max_pages=10)
    assert [event.event_id for event in events] == ["1", "2", "3", "4"]
    assert offsets == [0, 2, 4]


async def test_fetch_weather_events_filters_non_weather() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        if offset == 0:
            return httpx.Response(
                200,
                json=[
                    _event("1", "highest-temperature-in-nyc-on-november-10-2026"),
                    _event("2", "where-will-2026-rank-among-the-hottest-years"),
                ],
            )
        if offset == 2:
            return httpx.Response(
                200,
                json=[_event("3", "lowest-temperature-in-nyc-on-november-10-2026")],
            )
        return httpx.Response(200, json=[])

    client = _client(handler)
    events = await client.fetch_weather_events(limit=2)
    assert [event.event_id for event in events] == ["1", "3"]


async def test_limit_is_capped_at_gamma_maximum() -> None:
    seen_limit: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_limit.append(request.url.params["limit"])
        return httpx.Response(200, json=[])

    client = _client(handler)
    await client.fetch_events(limit=500)
    assert seen_limit == ["100"]


async def test_fetch_event_by_slug_exact_match() -> None:
    slug = "highest-temperature-in-nyc-on-november-10-2026"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["slug"] == slug
        return httpx.Response(200, json=[_event("1", slug)])

    client = _client(handler)
    event = await client.fetch_event_by_slug(slug)
    assert event is not None
    assert event.slug == slug


async def test_probe_weather_events_builds_canonical_v1_and_v2_slugs() -> None:
    seen_slugs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        slug = request.url.params["slug"]
        seen_slugs.append(slug)
        return httpx.Response(200, json=[_event(slug, slug)])

    client = _client(handler)
    events = await client.probe_weather_events(["nyc"], [date(2026, 11, 10)])
    assert len(events) == 4
    assert set(seen_slugs) == {
        "highest-temperature-in-nyc-on-november-10-2026",
        "lowest-temperature-in-nyc-on-november-10-2026",
        "polyv2-highest-temperature-in-nyc-on-november-10-2026",
        "polyv2-lowest-temperature-in-nyc-on-november-10-2026",
    }


async def test_fetch_weather_events_queries_both_versions_and_dedupes() -> None:
    seen_versions: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        version = request.url.params.get("version")
        seen_versions.append(version)
        slug = (
            "polyv2-highest-temperature-in-london-on-november-10-2026"
            if version == "v2"
            else "highest-temperature-in-london-on-november-10-2026"
        )
        return httpx.Response(200, json=[_event(f"{version}-event", slug)])

    client = _client(handler)
    events = await client.fetch_weather_events(limit=100)
    assert seen_versions == ["v1", "v2"]
    assert [event.event_id for event in events] == ["v1-event", "v2-event"]


async def test_fetch_v2_event_by_slug_sends_version_filter() -> None:
    slug = "polyv2-highest-temperature-in-london-on-november-10-2026"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["slug"] == slug
        assert request.url.params["version"] == "v2"
        return httpx.Response(200, json=[_event("v2-event", slug)])

    client = _client(handler)
    event = await client.fetch_event_by_slug(slug)
    assert event is not None
    assert event.event_id == "v2-event"


async def test_fetch_event_by_slug_returns_none_when_missing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    client = _client(handler)
    assert await client.fetch_event_by_slug("missing") is None


async def test_non_list_payload_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": "bad"})

    client = _client(handler)
    with pytest.raises(Exception, match="unexpected /events payload"):
        await client.fetch_events()


async def test_fetch_all_events_passes_date_window_and_optional_active() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(dict(request.url.params))
        return httpx.Response(200, json=[])

    client = _client(handler)
    await client.fetch_all_events(
        active=None,
        closed=True,
        start_date_min=date(2024, 12, 30),
        start_date_max=date(2025, 1, 31),
    )
    assert seen["closed"] == "true"
    assert seen["start_date_min"] == "2024-12-30"
    assert seen["start_date_max"] == "2025-01-31"
    assert "active" not in seen


async def test_fetch_events_by_ids_batches_and_keeps_closed_events() -> None:
    seen: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        ids = request.url.params.get_list("id")
        seen.append(ids)
        # Gamma may return unrelated ids; only the requested ones are kept.
        return httpx.Response(
            200, json=[_event(i, f"slug-{i}", active=False, closed=True) for i in ids]
            + [_event("other", "slug-other")],
        )

    client = _client(handler)
    events = await client.fetch_events_by_ids(["1", "2", "2", "3"], batch_size=2)
    assert seen == [["1", "2"], ["3"]]
    assert [(event.event_id, event.closed) for event in events] == [
        ("1", True),
        ("2", True),
        ("3", True),
    ]
